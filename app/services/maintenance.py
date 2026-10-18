"""分区（H-16）与备份 / 恢复演练（H-17）：运维状态一页看清，异常直接标出来。

- 分区：8 张分区父表各自已建到哪个月；下个月的分区没建 = 月底起写入全部失败（标红）。
  同时做权限自检：任一子分区对 geo_app 有权限即标红——直查子分区会绕过 RLS、能删审计日志（《数据库设计》§1）
- 建分区只走 create_monthly_partitions()，用迁移角色执行（父表 owner），与 create-partitions 同一条路径
- 备份：backup.sh 跑完写一条记录，失败触发 backup_failed 告警；恢复演练由 owner 登记，每月一次
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import create_engine, select, text

from app.config import get_settings
from app.core.timeutil import BIZ_TZ, biz_date, month_start, utcnow
from app.db.models import AppUser, BackupRecord
from app.db.session import system_session
from app.services import alerts, audit
from app.services.audit import Actor

# 与 create_monthly_partitions() 里的清单一致
PARENTS = (
    "raw_answer", "answer_reference", "answer_brand_ranking", "answer_keyword_eval",
    "answer_video", "cost_record", "llm_call_log", "audit_log",
)  # fmt: skip
BACKUP_WARN_HOURS = 26  # 每天 05:00 一次，晚一个周期多一点就该看了
BACKUP_ERROR_HOURS = 50
DRILL_WARN_DAYS = 35  # 每月一次恢复演练


# ---- H-16 分区 -----------------------------------------------------------------------------


@dataclass
class Partition:
    name: str
    month: date | None
    rows: int  # 估计值（统计信息），没分析过的为 0
    size_bytes: int
    leaked: bool  # geo_app 对这个子分区有任何权限


@dataclass
class ParentStatus:
    table: str
    partitions: list[Partition]
    latest: date | None
    months_ahead: int | None  # 已建到本月之后的第几个月；没有本月分区为负数或 None
    level: str  # ok / warn / error
    detail: str


_PARTITIONS = text("""
SELECT parent.relname AS parent, child.relname AS name,
       GREATEST(child.reltuples, 0)::bigint AS rows,
       pg_total_relation_size(child.oid) AS size,
       has_table_privilege('geo_app', child.oid, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') AS leaked
FROM pg_inherits i
JOIN pg_class parent ON parent.oid = i.inhparent
JOIN pg_class child ON child.oid = i.inhrelid
WHERE parent.relname = ANY(:parents)
ORDER BY parent.relname, child.relname
""")


def _month_of(name: str) -> date | None:
    suffix = name.rsplit("_", 1)[-1]
    if len(suffix) == 6 and suffix.isdigit():
        return date(int(suffix[:4]), int(suffix[4:]), 1)
    return None


def _months_between(a: date, b: date) -> int:
    return (b.year - a.year) * 12 + b.month - a.month


def partitions(today: date | None = None) -> list[ParentStatus]:
    this_month = month_start(today or biz_date())
    with system_session() as s:
        rows = s.execute(_PARTITIONS, {"parents": list(PARENTS)}).all()
    by_parent: dict[str, list[Partition]] = {t: [] for t in PARENTS}
    for r in rows:
        by_parent[r.parent].append(Partition(r.name, _month_of(r.name), int(r.rows), int(r.size), bool(r.leaked)))
    out = []
    for table, parts in by_parent.items():
        months = [p.month for p in parts if p.month]
        latest = max(months) if months else None
        ahead = _months_between(this_month, latest) if latest else None
        leaked = [p.name for p in parts if p.leaked]
        if leaked:
            names = "、".join(leaked)
            level, detail = "error", f"{names} 对 geo_app 有权限：直查会绕过 RLS，补建分区会顺带收回"
        elif ahead is None or ahead < 0:
            level, detail = "error", "本月的分区不存在：这张表现在的写入全部失败，立即补建"
        elif ahead == 0:
            level, detail = "error", "下个月的分区还没建：月底之后写入会全部失败"
        elif ahead == 1:
            level, detail = "warn", "只建到下个月：每月 25 日的计划任务应该已经建好，检查它是否在跑"
        else:
            level, detail = "ok", f"已建到 {latest:%Y-%m}"
        out.append(ParentStatus(table, parts, latest, ahead, level, detail))
    return out


def create_partitions(months: int, actor: Actor | None = None) -> None:
    """建本月起未来 N 个月的分区（幂等；对已有分区重复执行会再次收回 geo_app 的权限）。必须用迁移角色。"""
    engine = create_engine(get_settings().migration_database_url.get_secret_value())
    try:
        with engine.begin() as conn:
            for i in range(months + 1):
                conn.execute(
                    text(
                        "SELECT create_monthly_partitions((date_trunc('month', CURRENT_DATE) "
                        "+ make_interval(months => :i))::DATE)"
                    ),
                    {"i": i},
                )
    finally:
        engine.dispose()
    if actor is not None:
        audit.record(audit.Action.CONFIG_CHANGE, actor, object_type="partitions", detail={"months_ahead": months})


# ---- H-17 备份与恢复演练 ---------------------------------------------------------------------


def record_backup(
    status: str,
    *,
    file_name: str | None = None,
    size_bytes: int | None = None,
    started_at: datetime | None = None,
    step: str | None = None,
    note: str | None = None,
) -> int:
    """backup.sh 跑完调用（record-backup）。失败带出错的步骤，并触发 backup_failed 告警。"""
    with system_session() as s, s.begin():
        row = BackupRecord(kind="backup", status=status, started_at=started_at, finished_at=utcnow(),
                           file_name=file_name, size_bytes=size_bytes, note=note,
                           detail={"failed_step": step} if step else None)  # fmt: skip
        s.add(row)
        s.flush()
        record_id = row.id
    if status == "failed":
        alerts.raise_alert(
            "backup_failed", alerts.Level.HIGH, "数据库备份失败",
            f"出错的步骤：{step or '未知'}。先手动备份一次（《运维手册》§5.1），再查原因",
        )  # fmt: skip
    return record_id


def record_drill(
    status: str,
    actor: Actor,
    *,
    file_name: str | None,
    started_at: datetime | None,
    finished_at: datetime | None,
    detail: dict[str, Any] | None,
    note: str | None,
) -> int:
    with system_session() as s, s.begin():
        row = BackupRecord(kind="restore_drill", status=status, started_at=started_at,
                           finished_at=finished_at or utcnow(), file_name=file_name, detail=detail or None,
                           note=note, created_by=actor.user_id)  # fmt: skip
        s.add(row)
        s.flush()
        record_id = row.id
    audit.record(audit.Action.CONFIG_CHANGE, actor, object_type="backup_record", object_id=record_id,
                 detail={"restore_drill": status, "file": file_name})  # fmt: skip
    return record_id


@dataclass
class BackupStatus:
    backups: list[tuple[BackupRecord, str | None]]  # (记录, 登记人邮箱)
    drills: list[tuple[BackupRecord, str | None]]
    consecutive_failures: int
    last_success_at: datetime | None
    hours_since_success: float | None
    backup_level: str
    backup_detail: str
    last_drill_at: datetime | None
    days_since_drill: int | None
    drill_level: str
    drill_detail: str


def backup_status(now: datetime | None = None) -> BackupStatus:
    now = now or utcnow()
    with system_session() as s:

        def recent(kind: str, limit: int) -> list[tuple[BackupRecord, str | None]]:
            q = (
                select(BackupRecord, AppUser.email)
                .outerjoin(AppUser, AppUser.id == BackupRecord.created_by)
                .where(BackupRecord.kind == kind)
                .order_by(BackupRecord.finished_at.desc(), BackupRecord.id.desc())
                .limit(limit)
            )
            return [(r, e) for r, e in s.execute(q)]

        backups, drills = recent("backup", 30), recent("restore_drill", 12)
        last_ok = s.scalar(
            select(BackupRecord.finished_at)
            .where(BackupRecord.kind == "backup", BackupRecord.status == "succeeded")
            .order_by(BackupRecord.finished_at.desc())
            .limit(1)
        )
        last_drill = s.scalar(
            select(BackupRecord.finished_at)
            .where(BackupRecord.kind == "restore_drill", BackupRecord.status == "succeeded")
            .order_by(BackupRecord.finished_at.desc())
            .limit(1)
        )
        s.expunge_all()
    failures = 0
    for r, _ in backups:
        if r.status != "failed":
            break
        failures += 1
    hours = round((now - last_ok).total_seconds() / 3600, 1) if last_ok else None
    if hours is None:
        b_level, b_detail = "error", "还没有成功的备份记录：确认 backup.sh 的计划任务在跑、且装了 record-backup 这一步"
    elif hours > BACKUP_ERROR_HOURS:
        b_level, b_detail = "error", f"距上次成功备份已 {hours:.0f} 小时"
    elif hours > BACKUP_WARN_HOURS or failures:
        b_level = "warn"
        b_detail = f"最近连续失败 {failures} 次" if failures else f"距上次成功备份已 {hours:.0f} 小时"
    else:
        b_level, b_detail = "ok", f"{last_ok.astimezone(BIZ_TZ):%m-%d %H:%M} 备份成功"
    days = (now - last_drill).days if last_drill else None
    if days is None:
        d_level, d_detail = "warn", "还没有登记过恢复演练：没演练过的备份等于没有备份"
    elif days > DRILL_WARN_DAYS:
        d_level, d_detail = "warn", f"距上次成功演练已 {days} 天（每月一次）"
    else:
        d_level, d_detail = "ok", "今天演练成功" if days == 0 else f"{days} 天前演练成功"
    return BackupStatus(
        backups=backups, drills=drills, consecutive_failures=failures, last_success_at=last_ok,
        hours_since_success=hours, backup_level=b_level, backup_detail=b_detail, last_drill_at=last_drill,
        days_since_drill=days, drill_level=d_level, drill_detail=d_detail,
    )  # fmt: skip
