"""客户数据删除（H-20，M6 第 3 批，《开发执行方案》§6 M6 口径 1、3）。只给 owner，不可逆。

- 删什么：从系统目录枚举带 workspace_id 的表（与迁移 010 开 RLS 同一套发现方式，新加的租户表自动纳入，不靠手写
  清单），去掉保留的审计日志与成本日汇总，按外键依赖排序后逐表删除；对象存储按 workspace_prefixes() 逐个前缀删除
- 留什么：审计日志（只能追加）、成本日汇总（财务记录）、客户行本身（名称、套餐、服务期、服务费；联系人与备注清空）
- 删完做零残留扫描，任一项不为零就失败、不改成「已归档」；删除是幂等的，修好后重跑即可
- 删除任务挂在系统名下（async_job.workspace_id 为空）：它要删该客户的全部异步任务记录
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select, text, update

from app.core.errors import Conflict, NotFound, Unprocessable
from app.core.logging import get_logger
from app.core.storage import get_storage, workspace_prefixes
from app.core.timeutil import utcnow
from app.db.models import AppUser, AsyncJob, MfaRecoveryCode, UserSession, UserWorkspaceRole, Workspace
from app.db.session import system_session
from app.services import audit, data_export, workspaces
from app.services.audit import Actor

log = get_logger(__name__)

KEEP = ("audit_log", "daily_cost_summary")  # 审计日志只能追加；成本日汇总是财务记录（口径 3）
CHUNK = 5000
ACTIVE = ("queued", "running")
DELETED_NAME = "已删除的客户账号"

_TABLES = text("""
SELECT c.relname FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'workspace_id' AND NOT a.attisdropped
WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND NOT c.relispartition
ORDER BY c.relname
""")
_EDGES = text("""
SELECT con.conrelid::regclass::text, con.confrelid::regclass::text FROM pg_constraint con
WHERE con.contype = 'f' AND con.conparentid = 0 AND con.connamespace = 'public'::regnamespace
""")


class PurgeError(Exception):
    """预期内的失败（扫描发现残留、客户状态不对）：记到任务上，页面能看到原因。"""


def _ident(name: str) -> str:
    """表名来自系统目录，仍按标识符转义后再拼进 SQL。"""
    return '"' + name.replace('"', '""') + '"'


def tenant_tables(s) -> list[str]:
    """带 workspace_id 的表（不含保留的两张），子表在前、被引用的在后。"""
    tables = [t for (t,) in s.execute(_TABLES) if t not in KEEP]
    deps: dict[str, set[str]] = {t: set() for t in tables}  # 表 → 引用它、必须先删的子表
    for child, parent in s.execute(_EDGES):
        if child in deps and parent in deps and child != parent:
            deps[parent].add(child)
    ordered: list[str] = []
    while deps:
        ready = sorted(t for t, children in deps.items() if not children - set(ordered))
        if not ready:
            raise PurgeError(f"租户表之间的外键成环，排不出删除顺序：{sorted(deps)}")
        for t in ready:
            ordered.append(t)
            del deps[t]
    return ordered


def _count(s, table: str, workspace_id: int) -> int:
    return s.scalar(text(f"SELECT count(*) FROM {_ident(table)} WHERE workspace_id = :ws"), {"ws": workspace_id})


# ---- 前置条件与预览 ---------------------------------------------------------------------------


@dataclass
class Preview:
    ws: Workspace
    blockers: list[tuple[str, str]]  # (错误码, 说明)：为空才能删
    counts: dict[str, int]  # 各表要删的行数（只列不为 0 的）
    latest_export: Any
    last_job: AsyncJob | None


def _active_purge(s, workspace_id: int) -> AsyncJob | None:
    return s.scalar(
        select(AsyncJob).where(AsyncJob.job_type == "workspace_purge", AsyncJob.status.in_(ACTIVE),
                               AsyncJob.params["workspace_id"].astext == str(workspace_id)).limit(1)
    )  # fmt: skip


def _blockers(s, ws: Workspace) -> list[tuple[str, str]]:
    out = []
    if ws.data_deleted_at is not None:
        return [("DATA_DELETED", "这个客户的数据已经删除")]
    if ws.status not in workspaces.RETAINING:
        out.append(("NOT_TERMINATED", "只有已终止的客户能删除数据：先在「客户与套餐」改为已终止"))
    if _active_purge(s, ws.id) is not None:
        out.append(("DELETION_RUNNING", "删除任务正在进行"))
    elif s.scalar(select(func.count()).select_from(AsyncJob)
                  .where(AsyncJob.workspace_id == ws.id, AsyncJob.status.in_(ACTIVE))):  # fmt: skip
        out.append(("JOB_RUNNING", "这个客户还有在排队或运行的后台任务（如导出），完成后再删"))
    return out


def preview(workspace_id: int) -> Preview:
    with system_session() as s:
        ws = s.get(Workspace, workspace_id)
        if ws is None or ws.deleted_at is not None:
            raise NotFound()
        blockers = _blockers(s, ws)
        counts = {}
        if ws.data_deleted_at is None:
            for t in tenant_tables(s):
                if n := _count(s, t, workspace_id):
                    counts[t] = n
        last_job = s.scalar(
            select(AsyncJob).where(AsyncJob.job_type == "workspace_purge",
                                   AsyncJob.params["workspace_id"].astext == str(workspace_id))
            .order_by(AsyncJob.id.desc()).limit(1)
        )  # fmt: skip
        s.expunge_all()
    return Preview(ws, blockers, counts, data_export.latest_downloaded(workspace_id), last_job)


@dataclass(frozen=True)
class Started:
    job_id: int
    task_id: str


def start(workspace_id: int, confirm_name: str, skip_export: bool, actor: Actor) -> Started:
    """校验前置条件、建系统级删除任务（提交后由调用方派发）。"""
    with system_session() as s, s.begin():
        ws = s.get(Workspace, workspace_id, with_for_update=True)  # 锁住客户行：并发发起只放过一个
        if ws is None or ws.deleted_at is not None:
            raise NotFound()
        blockers = _blockers(s, ws)
        if blockers:
            code, message = blockers[0]
            raise Conflict(message, code=code)
        if confirm_name.strip() != ws.name:
            raise Unprocessable("客户名称不一致：请照着页面上的名称完整输入", code="CONFIRM_MISMATCH")
        export = data_export.latest_downloaded(workspace_id)
        if export is None and not skip_export:
            raise Conflict("还没有下载过这个客户的导出包：先导出并下载，或勾选「不导出直接删除」",
                           code="EXPORT_REQUIRED")  # fmt: skip
        params = {"workspace_id": workspace_id, "skip_export": skip_export, "export_id": export.id if export else None}
        job = AsyncJob(job_type="workspace_purge", workspace_id=None, created_by=actor.user_id, params=params)
        s.add(job)
        s.flush()
        started = Started(job.id, str(job.public_id))
    audit.record(audit.Action.DELETE, actor, workspace_id=workspace_id, object_type="workspace_data",
                 object_id=workspace_id, detail={"stage": "requested", **params, "job_id": started.job_id})  # fmt: skip
    return started


# ---- 删除与扫描 -----------------------------------------------------------------------------------


def _delete_rows(table: str, workspace_id: int, beat: Callable[[], None]) -> int:
    """分批删、每批一个事务。按 (tableoid, ctid) 定位：分区表的 ctid 只在单个分区内唯一，只按 ctid 会误删别的分区。"""
    t = _ident(table)
    sql = text(f"""
        WITH doomed AS (SELECT tableoid AS rel, ctid AS tid FROM {t} WHERE workspace_id = :ws LIMIT :n)
        DELETE FROM {t} USING doomed WHERE {t}.tableoid = doomed.rel AND {t}.ctid = doomed.tid
          AND {t}.workspace_id = :ws
    """)  # noqa: S608  表名来自系统目录且已转义
    total = 0
    while True:
        with system_session() as s, s.begin():
            n = s.execute(sql, {"ws": workspace_id, "n": CHUNK}).rowcount
        total += n
        beat()
        if n < CHUNK:
            return total


def _delete_files(prefix: str) -> int:
    storage = get_storage()
    return storage.delete(list(storage.list_keys(prefix)))


def _client_accounts(workspace_id: int) -> list[int]:
    with system_session() as s:
        return list(s.scalars(select(UserWorkspaceRole.user_id).where(
            UserWorkspaceRole.workspace_id == workspace_id, UserWorkspaceRole.role == "client")))  # fmt: skip


def _anonymize(user_ids: list[int]) -> int:
    """客户账号匿名化并停用。账号行留着（审计日志与其他记录按 id 引用它），能认出人的信息都清掉。"""
    if not user_ids:
        return 0
    now = utcnow()
    with system_session() as s, s.begin():
        n = s.execute(
            update(AppUser).where(AppUser.id.in_(user_ids), AppUser.user_type == "client").values(
                email=func.concat("deleted-", AppUser.id, "@deleted.invalid"), display_name=DELETED_NAME,
                password_hash=None, is_active=False, mfa_enabled=False, mfa_secret_enc=None, failed_attempts=0,
                locked_until=None, deleted_at=func.coalesce(AppUser.deleted_at, now), updated_at=now,
            )
        ).rowcount  # fmt: skip
        s.execute(UserSession.__table__.delete().where(UserSession.user_id.in_(user_ids)))
        s.execute(MfaRecoveryCode.__table__.delete().where(MfaRecoveryCode.user_id.in_(user_ids)))
    return n


@dataclass
class Residue:
    tables: dict[str, int] = field(default_factory=dict)
    files: dict[str, int] = field(default_factory=dict)
    workspace: list[str] = field(default_factory=list)
    accounts: list[int] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.tables or self.files or self.workspace or self.accounts)

    def describe(self) -> str:
        parts = [f"表 {t}：{n} 行" for t, n in self.tables.items()]
        parts += [f"文件 {p}：{n} 个" for p, n in self.files.items()]
        parts += [f"客户行的 {c} 没清空" for c in self.workspace]
        parts += [f"客户账号 #{u} 没匿名或还有会话" for u in self.accounts]
        return "；".join(parts)


def scan(workspace_id: int, accounts: list[int] = ()) -> Residue:
    """零残留扫描：与删除用同一套目录枚举（不复用删除的结果），按客户逐表计数、逐前缀列举。"""
    r = Residue()
    with system_session() as s:
        for t in tenant_tables(s):
            if n := _count(s, t, workspace_id):
                r.tables[t] = n
        ws = s.get(Workspace, workspace_id)
        r.workspace = [c for c in ("contact_name", "contact_email", "note") if getattr(ws, c)]
        for u in s.scalars(select(AppUser).where(AppUser.id.in_(list(accounts) or [0]))):
            sessions = s.scalar(select(func.count()).select_from(UserSession).where(UserSession.user_id == u.id))
            if u.is_active or u.display_name != DELETED_NAME or not u.email.endswith("@deleted.invalid") or sessions:
                r.accounts.append(u.id)
    storage = get_storage()
    for prefix in workspace_prefixes(workspace_id):
        if n := sum(1 for _ in storage.list_keys(prefix)):
            r.files[prefix] = n
    return r


def run(workspace_id: int, actor: Actor, beat: Callable[[], None] = lambda: None) -> dict[str, Any]:
    """删除任务本体。前置条件在发起时校验过，这里只再确认状态（任务可能排了一会儿队）。"""
    with system_session() as s:
        ws = s.get(Workspace, workspace_id)
        if ws is None or ws.data_deleted_at is not None or ws.status not in workspaces.RETAINING:
            raise PurgeError("客户不存在、数据已删除或不是已终止状态")
        tables = tenant_tables(s)
    accounts = _client_accounts(workspace_id)  # 角色表一删就找不到了，先记下
    deleted = {t: n for t in tables if (n := _delete_rows(t, workspace_id, beat))}
    files = sum(_delete_files(p) for p in workspace_prefixes(workspace_id))
    beat()
    anonymized = _anonymize(accounts)
    with system_session() as s, s.begin():
        s.execute(update(Workspace).where(Workspace.id == workspace_id)
                  .values(contact_name=None, contact_email=None, note=None, updated_at=utcnow()))  # fmt: skip
    residue = scan(workspace_id, accounts)
    result = {"tables": deleted, "rows": sum(deleted.values()), "files": files, "accounts": anonymized,
              "kept": list(KEEP) + ["workspace"]}  # fmt: skip
    if residue:
        found = residue.describe()
        log.error("purge_residue", workspace_id=workspace_id, residue=found)
        audit.record(audit.Action.DELETE, actor, workspace_id=workspace_id, object_type="workspace_data",
                     object_id=workspace_id, detail={"stage": "failed", **result, "residue": found})  # fmt: skip
        raise PurgeError(f"零残留扫描没通过，客户没有改成已归档（删除可以重跑）：{found}")
    now = utcnow()
    with system_session() as s, s.begin():
        s.execute(update(Workspace).where(Workspace.id == workspace_id)
                  .values(status="archived", data_deleted_at=now, updated_at=now))  # fmt: skip
    audit.record(audit.Action.DELETE, actor, workspace_id=workspace_id, object_type="workspace_data",
                 object_id=workspace_id, detail={"stage": "done", **result})  # fmt: skip
    return result
