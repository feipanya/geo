"""客户数据导出（H-20，M6 第 1 批，《开发执行方案》§6 M6 口径 2）。

导出 = 客户自己提供的资料 + 客户视图里本来就能看到的数据。成本、配额、数据供应商、检索词与推荐追问、推理过程、
原始响应、校正记录、对照组、未发布的文章与报告、模型初稿、模型与 prompt 版本一概不进包——
与客户只读端同一个原则：只写客户该看的字段，而不是导出整张表再删列（新加的列极易漏删）。
tests/security/test_data_export_leak.py 用 M5 的金丝雀世界验证。

- 读库用该客户的作用域会话（RLS 只放行这一个客户，查询写错也读不到别的客户）、按品牌分段、流式读取
- 读对象存储（截图、报告 PPTX）之前先关掉数据库会话：外部调用不占连接（《开发执行方案》§1.3）
- 写 ZIP 是 CPU 活，Worker 是 gevent 协程池：每写一段 `time.sleep(0)` 让出一次
"""

import csv
import hashlib
import io
import json
import secrets
import tempfile
import time
import zipfile
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from app.core.errors import Conflict, NotFound
from app.core.logging import get_logger
from app.core.storage import get_storage
from app.core.timeutil import BIZ_TZ, biz_date, utcnow
from app.db.models import (
    AnswerBrandRanking,
    AnswerReference,
    AppUser,
    ArticleUrl,
    AsyncJob,
    Brand,
    BrandAlias,
    BrandGuideline,
    Competitor,
    CompetitorAlias,
    KbDocument,
    OwnedDomain,
    PlatformDict,
    Question,
    RawAnswer,
    Report,
    Workspace,
    WorkspaceExport,
)
from app.db.session import system_session, workspace_session
from app.services import analysis, delivery, exports, metrics
from app.services.audit import Actor
from app.services.metrics import AE, answer_effective
from app.services.publishing import PLATFORM_NAMES
from app.services.reports import QUADRANT_LABELS, SENTIMENT_LABELS

log = get_logger(__name__)

EXPIRE_AFTER = timedelta(days=7)
ZIP_TYPE = "application/zip"
ROWS_PER_YIELD = 2000
RUNNING = ("queued", "running")
OWNER_LABELS = {"own": "我方", "competitor": "竞品", "third": "第三方"}
SOURCE_LABELS = {"upload": "上传文件", "url": "网址", "manual": "手工录入"}


class ExportError(Exception):
    """预期内的失败（客户已不存在、数据已删除）：只记到导出记录与任务上。"""


@dataclass(frozen=True)
class Started:
    export_id: int
    job_id: int
    task_id: str


@dataclass(frozen=True)
class ExportRow:
    export: WorkspaceExport
    status: str  # 任务被清扫（Worker 中途退出）时显示为 failed
    error: str | None
    task_id: str | None
    created_by_email: str | None


# ---- 发起、查看、下载、过期 -----------------------------------------------------------------


def start(workspace_id: int, include_screenshots: bool, actor: Actor) -> Started:
    """发起导出：先写导出记录与异步任务，提交后由调用方派发 Celery（id 已落库）。"""
    with system_session() as s, s.begin():
        ws = s.get(Workspace, workspace_id, with_for_update=True)  # 锁住客户行：并发发起只放过一个
        if ws is None or ws.deleted_at is not None:
            raise NotFound()
        if ws.data_deleted_at is not None:
            raise Conflict("这个客户的数据已删除，没有可导出的内容", code="DATA_DELETED")
        if _running(s, workspace_id) is not None:
            raise Conflict("这个客户已有一份导出在打包，完成后再发起", code="EXPORT_RUNNING")
        job = AsyncJob(job_type="export", workspace_id=workspace_id, created_by=actor.user_id)
        s.add(job)
        s.flush()
        row = WorkspaceExport(workspace_id=workspace_id, include_screenshots=include_screenshots, job_id=job.id,
                              created_by=actor.user_id)  # fmt: skip
        s.add(row)
        s.flush()
        job.params = {"export_id": row.id}
        started = Started(row.id, job.id, str(job.public_id))
    # owner 不限额，这里只留痕（《开发执行方案》§6 M6 第 1 批：发起与下载各算一次导出）
    exports.consume(actor, user_type="internal", is_owner=True, kind="workspace_data", workspace_id=workspace_id,
                    object_type="workspace_export", object_id=started.export_id,
                    detail={"include_screenshots": include_screenshots})  # fmt: skip
    return started


def _running(s: Session, workspace_id: int) -> WorkspaceExport | None:
    """还在排队或打包的导出。任务已被清扫成失败的不算（否则一次 Worker 崩溃就永远发起不了）。"""
    return s.scalar(
        select(WorkspaceExport)
        .join(AsyncJob, AsyncJob.id == WorkspaceExport.job_id)
        .where(WorkspaceExport.workspace_id == workspace_id, WorkspaceExport.status.in_(RUNNING),
               AsyncJob.status.in_(RUNNING))
        .limit(1)
    )  # fmt: skip


def list_exports(workspace_id: int, limit: int = 20) -> list[ExportRow]:
    with system_session() as s:
        if s.get(Workspace, workspace_id) is None:
            raise NotFound()
        rows = s.execute(
            select(WorkspaceExport, AsyncJob.status, AsyncJob.error, AsyncJob.public_id, AppUser.email)
            .outerjoin(AsyncJob, AsyncJob.id == WorkspaceExport.job_id)
            .outerjoin(AppUser, AppUser.id == WorkspaceExport.created_by)
            .where(WorkspaceExport.workspace_id == workspace_id)
            .order_by(WorkspaceExport.id.desc())
            .limit(limit)
        ).all()  # fmt: skip
        s.expunge_all()
    out = []
    for e, job_status, job_error, public_id, email in rows:
        status, error = e.status, e.error
        if status in RUNNING and job_status == "failed":
            status, error = "failed", job_error or "打包任务中断"
        out.append(ExportRow(e, status, error, str(public_id) if public_id else None, email))
    return out


def latest_downloaded(workspace_id: int) -> WorkspaceExport | None:
    """最近一份下载过的导出包（删除客户数据的前置条件之一，第 3 批）。"""
    with system_session() as s:
        row = s.scalar(
            select(WorkspaceExport)
            .where(WorkspaceExport.workspace_id == workspace_id, WorkspaceExport.download_count > 0)
            .order_by(WorkspaceExport.last_downloaded_at.desc())
            .limit(1)
        )  # fmt: skip
        if row is not None:
            s.expunge(row)
        return row


@dataclass(frozen=True)
class Download:
    filename: str
    size: int | None
    chunks: Iterator[bytes]


def download(workspace_id: int, export_id: int, actor: Actor) -> Download:
    """经鉴权流式返回（不签发对象存储直链）；每次下载计数、写审计。"""
    now = utcnow()
    with system_session() as s, s.begin():
        e = s.get(WorkspaceExport, export_id, with_for_update=True)
        if e is None or e.workspace_id != workspace_id:
            raise NotFound()
        if e.status == "expired" or (e.expires_at is not None and e.expires_at <= now):
            raise Conflict("导出包已过期（只保留 7 天），请重新发起导出", code="EXPORT_EXPIRED")
        if e.status != "succeeded" or not e.oss_key:
            raise Conflict("导出包还没有生成好", code="EXPORT_NOT_READY")
        e.download_count += 1
        e.last_downloaded_at = now
        key, size, created = e.oss_key, e.size_bytes, e.created_at
    exports.consume(actor, user_type="internal", is_owner=True, kind="workspace_data_download",
                    workspace_id=workspace_id, object_type="workspace_export", object_id=export_id)  # fmt: skip
    name = f"data-export-{workspace_id}-{created.astimezone(BIZ_TZ):%Y%m%d}-{export_id}.zip"
    return Download(name, size, get_storage().stream(key))


def purge_expired(now: datetime | None = None) -> int:
    """每天一次（`python -m app.cli purge-exports`）：过期的导出包删文件，记录留着（状态改 expired）。"""
    now = now or utcnow()
    with system_session() as s:
        due = s.execute(
            select(WorkspaceExport.id, WorkspaceExport.oss_key)
            .where(WorkspaceExport.status == "succeeded", WorkspaceExport.expires_at <= now)
        ).all()  # fmt: skip
    storage = get_storage()
    for export_id, key in due:
        if key:
            storage.delete([key])
        with system_session() as s, s.begin():
            s.execute(update(WorkspaceExport).where(WorkspaceExport.id == export_id)
                      .values(status="expired", oss_key=None))  # fmt: skip
    return len(due)


# ---- 打包 ---------------------------------------------------------------------------------------


def run(export_id: int, beat: Callable[[float], None] = lambda _: None) -> dict[str, Any]:
    """异步任务里执行：写本地临时文件 → 上传 → 记录大小、SHA-256、各文件行数。失败把原因记到导出记录上。"""
    with system_session() as s, s.begin():
        e = s.get(WorkspaceExport, export_id, with_for_update=True)
        if e is None:
            raise ExportError("导出记录不存在")
        if e.status != "queued":
            raise ExportError(f"导出记录状态是 {e.status}，不重复打包")  # acks_late 重放时不重做
        e.status = "running"
        workspace_id, include_screenshots = e.workspace_id, e.include_screenshots
    try:
        summary, key, size, digest = _build_and_upload(workspace_id, export_id, include_screenshots, beat)
    except Exception as exc:
        reason = str(exc) if isinstance(exc, ExportError) else f"打包出错：{type(exc).__name__}"
        with system_session() as s, s.begin():
            s.execute(update(WorkspaceExport).where(WorkspaceExport.id == export_id)
                      .values(status="failed", error=reason[:2000], finished_at=utcnow()))  # fmt: skip
        raise
    now = utcnow()
    with system_session() as s, s.begin():
        s.execute(
            update(WorkspaceExport).where(WorkspaceExport.id == export_id).values(
                status="succeeded", oss_key=key, size_bytes=size, sha256=digest, summary=summary,
                finished_at=now, expires_at=now + EXPIRE_AFTER,
            )
        )  # fmt: skip
    return {"export_id": export_id, "size_bytes": size, **summary}


def _build_and_upload(
    workspace_id: int, export_id: int, include_screenshots: bool, beat: Callable[[float], None]
) -> tuple[dict[str, int], str, int, str]:
    with system_session() as s:
        ws = s.get(Workspace, workspace_id)
        if ws is None or ws.data_deleted_at is not None:
            raise ExportError("客户不存在或数据已删除")
        customer = ws.name
    vendor = delivery.resolve(workspace_id).name
    with tempfile.TemporaryDirectory(prefix="data-export-") as tmp:
        path = Path(tmp) / "export.zip"
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            pkg = _Package(zf)
            summary = _write_all(pkg, workspace_id, include_screenshots, beat)
            pkg.text("README.txt", _readme(customer, vendor, include_screenshots, summary))
            pkg.text("manifest.json", json.dumps(pkg.manifest(customer), ensure_ascii=False, indent=2))
        size = path.stat().st_size
        digest = _sha256(path)
        key = f"exports/{workspace_id}/{export_id}-{secrets.token_hex(8)}.zip"
        get_storage().put_file(key, path, ZIP_TYPE)
    return summary, key, size, digest


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


class _Entry(io.RawIOBase):
    """包内一个文件：边写边算 SHA-256 与字节数，写进 manifest。"""

    def __init__(self, raw) -> None:
        self.raw, self.hash, self.bytes = raw, hashlib.sha256(), 0

    def writable(self) -> bool:
        return True

    def write(self, b) -> int:
        self.hash.update(b)
        self.bytes += len(b)
        return self.raw.write(b)


@dataclass
class _Package:
    zf: zipfile.ZipFile
    files: list[dict[str, Any]] = field(default_factory=list)

    def _open(self, name: str, stored: bool = False) -> _Entry:
        info = zipfile.ZipInfo(name, date_time=datetime.now(BIZ_TZ).timetuple()[:6])
        info.compress_type = zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED
        return _Entry(self.zf.open(info, "w", force_zip64=True))

    def _close(self, name: str, entry: _Entry, rows: int | None) -> None:
        entry.raw.close()
        self.files.append({"name": name, "rows": rows, "bytes": entry.bytes, "sha256": entry.hash.hexdigest()})

    def csv(self, name: str, header: list[str], rows: Iterable[Iterable[Any]]) -> int:
        """UTF-8 带 BOM（Excel 直接打开不乱码）；返回数据行数（不含表头）。"""
        entry = self._open(name)
        out = io.TextIOWrapper(io.BufferedWriter(entry), encoding="utf-8-sig", newline="")
        w = csv.writer(out)
        w.writerow(header)
        n = 0
        for row in rows:
            w.writerow([_cell(v) for v in row])
            n += 1
            if n % ROWS_PER_YIELD == 0:
                out.flush()
                time.sleep(0)  # gevent 下让出：别卡住同一 Worker 上的轮询与入库
        out.flush()
        out.detach().flush()
        self._close(name, entry, n)
        return n

    def text(self, name: str, content: str) -> None:
        self.data(name, content.encode("utf-8"))

    def data(self, name: str, content: bytes, stored: bool = False) -> None:
        entry = self._open(name, stored)
        entry.write(content)
        self._close(name, entry, None)

    def stream(self, name: str, chunks: Iterable[bytes]) -> None:
        """图片、PPTX 本身已压缩，原样存（不再压一遍白费 CPU）。"""
        entry = self._open(name, stored=True)
        for chunk in chunks:
            entry.write(chunk)
        self._close(name, entry, None)

    def manifest(self, customer: str) -> dict[str, Any]:
        return {"customer": customer, "generated_at": _ts(utcnow()), "files": self.files}


def _ts(v: datetime | None) -> str:
    return v.astimezone(BIZ_TZ).strftime("%Y-%m-%d %H:%M:%S") if v else ""


def _cell(v: Any) -> Any:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "是" if v else "否"
    if isinstance(v, datetime):
        return _ts(v)
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, list | tuple):
        return "；".join(str(x) for x in v)
    return v


# ---- 包里的每个文件 ---------------------------------------------------------------------------


@dataclass
class _Files:
    """数据库会话关掉之后才读对象存储的那些文件：(包内文件名, 对象 key)。"""

    screenshots: list[tuple[str, str]] = field(default_factory=list)
    pptx: list[tuple[str, str]] = field(default_factory=list)


def _write_all(pkg: _Package, workspace_id: int, include_screenshots: bool, beat) -> dict[str, int]:
    summary = dict.fromkeys(("brands", "knowledge", "questions", "answers", "sources", "articles", "reports",
                             "screenshots"), 0)  # fmt: skip
    files = _Files()
    with workspace_session(workspace_id) as s, s.begin():
        brands = list(s.scalars(select(Brand).where(Brand.deleted_at.is_(None)).order_by(Brand.id)))
        names = dict(s.execute(select(PlatformDict.code, PlatformDict.name)).all())
        summary["brands"] = pkg.csv(
            "brands.csv", ["品牌编号", "品牌", "官网", "公司", "简介", "目标人群", "是否启用", "创建时间", "目录"],
            ([b.id, b.name, b.domain, b.company, b.intro, b.audience, b.is_active, b.created_at, f"brand-{b.id}/"]
             for b in brands),
        )  # fmt: skip
        brand_ids = [b.id for b in brands]
    for i, brand_id in enumerate(brand_ids):
        with workspace_session(workspace_id) as s, s.begin():
            counts = _write_brand(pkg, s, brand_id, f"brand-{brand_id}/", names, include_screenshots, files)
        for k, v in counts.items():
            summary[k] += v
        beat(0.8 * (i + 1) / max(len(brand_ids), 1))
    storage = get_storage()  # 会话已关，下面是外部调用
    for name, key in files.pptx:
        pkg.stream(name, storage.stream(key))
    for i, (name, key) in enumerate(files.screenshots):
        pkg.stream(name, storage.stream(key))
        summary["screenshots"] += 1
        if (i + 1) % 200 == 0:
            beat(0.8 + 0.2 * (i + 1) / len(files.screenshots))
    return summary


def _write_brand(pkg: _Package, s: Session, brand_id: int, d: str, names: dict[str, str], include_screenshots: bool,
                 files: _Files) -> dict[str, int]:  # fmt: skip
    counts: dict[str, int] = {}
    pkg.csv(f"{d}aliases.csv", ["别名", "是否主名"],
            s.execute(select(BrandAlias.alias, BrandAlias.is_primary).where(BrandAlias.brand_id == brand_id)
                      .order_by(BrandAlias.id)))  # fmt: skip
    pkg.csv(f"{d}products.csv", ["产品", "说明", "品类"], s.execute(
        text("SELECT name, description, category FROM product WHERE brand_id = :b AND deleted_at IS NULL ORDER BY id"),
        {"b": brand_id}))  # fmt: skip
    competitors = list(s.scalars(
        select(Competitor)
        .where(Competitor.brand_id == brand_id, Competitor.deleted_at.is_(None), Competitor.is_confirmed)
        .order_by(Competitor.id)
    ))  # fmt: skip
    aliases: dict[int, list[str]] = {}
    for cid, alias in s.execute(select(CompetitorAlias.competitor_id, CompetitorAlias.alias)
                                .where(CompetitorAlias.competitor_id.in_([c.id for c in competitors]))):  # fmt: skip
        aliases.setdefault(cid, []).append(alias)
    pkg.csv(f"{d}competitors.csv", ["竞品", "简介", "域名", "别名"],
            ([c.name, c.intro, c.domains or [], aliases.get(c.id, [])] for c in competitors))  # fmt: skip
    domains = s.scalars(select(OwnedDomain).where(OwnedDomain.brand_id == brand_id).order_by(OwnedDomain.id))
    pkg.csv(f"{d}owned_domains.csv", ["域名", "路径前缀", "平台", "账号"], (
        [o.domain, o.url_prefix, PLATFORM_NAMES.get(o.platform_type, o.platform_type), o.account_name]
        for o in domains))  # fmt: skip
    g = s.scalar(select(BrandGuideline).where(BrandGuideline.brand_id == brand_id))
    pkg.text(f"{d}guideline.json", json.dumps(
        {"语气": g.tone if g else None, "必须包含": (g.must_include or []) if g else [],
         "禁用语": (g.forbidden_words or []) if g else []}, ensure_ascii=False, indent=2))  # fmt: skip

    docs = list(s.scalars(select(KbDocument).where(KbDocument.brand_id == brand_id).order_by(KbDocument.id)))
    with_text = [doc for doc in docs if doc.content]
    counts["knowledge"] = pkg.csv(f"{d}knowledge.csv", ["资料编号", "标题", "来源", "网址", "录入时间", "正文文件"], (
        [doc.id, doc.title, SOURCE_LABELS.get(doc.source_type or "", doc.source_type), doc.url, doc.created_at,
         f"knowledge/{doc.id}.md" if doc.content else ""] for doc in docs))  # fmt: skip
    for doc in with_text:
        head = f"# {doc.title}\n\n" + (f"来源：{doc.url}\n\n" if doc.url else "")
        pkg.text(f"{d}knowledge/{doc.id}.md", head + (doc.content or ""))

    counts["questions"] = pkg.csv(f"{d}questions.csv", ["问题编号", "问题", "是否在监测", "创建时间"], s.execute(
        select(Question.id, Question.text, Question.is_active, Question.created_at)
        .where(Question.brand_id == brand_id, Question.deleted_at.is_(None),
               Question.tier.in_(metrics.CUSTOMER_TIERS))  # 对照组是内部基线，不给客户
        .order_by(Question.id)))  # fmt: skip

    counts["answers"] = _answers(pkg, s, brand_id, d, names, include_screenshots, files)
    counts["sources"] = _sources(pkg, s, brand_id, d)
    _rankings(pkg, s, brand_id, d)
    counts["articles"] = _articles(pkg, s, brand_id, d)
    counts["reports"] = _reports(pkg, s, brand_id, d, files)
    return counts


def _customer_answers(brand_id: int):
    """该品牌客户层级（不含对照组）的回答：(id, run_date)。"""
    return (
        select(RawAnswer.id, RawAnswer.run_date)
        .join(Question, Question.id == RawAnswer.question_id)
        .where(RawAnswer.brand_id == brand_id, Question.tier.in_(metrics.CUSTOMER_TIERS))
    )


def _date_span(s: Session, brand_id: int) -> tuple[date, date] | None:
    lo, hi = s.execute(select(func.min(RawAnswer.run_date), func.max(RawAnswer.run_date))
                       .where(RawAnswer.brand_id == brand_id)).one()  # fmt: skip
    return (lo, hi) if lo else None


def _answers(pkg: _Package, s: Session, brand_id: int, d: str, names: dict[str, str], include_screenshots: bool,
             files: _Files) -> int:  # fmt: skip
    header = ["回答编号", "日期", "平台", "问题", "本品位置（第几个被推荐，空 = 未提及）", "情感", "四象限", "信源数",
              "我方信源数", "我方被引用数", "回答原文", "提及上下文", "完成时间", "截图"]  # fmt: skip
    span = _date_span(s, brand_id)
    if span is None:
        return pkg.csv(f"{d}answers.csv", header, ())
    refs = analysis.ref_stats(*span)
    quad = analysis.quadrant_case(refs.c.own_cited, refs.c.own, AE.mention_position).label("quadrant")
    q = (
        select(
            AE.id, AE.run_date, AE.platform_code, Question.text, AE.mention_position, AE.sentiment, quad,
            func.coalesce(refs.c.total, 0), func.coalesce(refs.c.own, 0), func.coalesce(refs.c.own_cited, 0),
            RawAnswer.answer_text, RawAnswer.mention_context, RawAnswer.completed_at, RawAnswer.screenshot_oss_key,
        )
        .select_from(answer_effective)
        .join(Question, Question.id == AE.question_id)
        .join(RawAnswer, (RawAnswer.id == AE.id) & (RawAnswer.run_date == AE.run_date))
        .outerjoin(refs, (refs.c.answer_id == AE.id) & (refs.c.run_date == AE.run_date))
        .where(AE.brand_id == brand_id, Question.tier.in_(metrics.CUSTOMER_TIERS))
        .order_by(AE.run_date, AE.id)
        .execution_options(yield_per=ROWS_PER_YIELD)
    )  # fmt: skip

    def rows():
        for r in s.execute(q):
            key = r.screenshot_oss_key
            shot = ""
            if key:
                if include_screenshots:
                    shot = f"screenshots/{r.id}.{key.rsplit('.', 1)[-1]}"
                    files.screenshots.append((f"{d}{shot}", key))
                else:
                    shot = "有（未随包导出）"
            yield [r.id, r.run_date, names.get(r.platform_code, r.platform_code), r.text, r.mention_position,
                   SENTIMENT_LABELS.get(r.sentiment or "", r.sentiment), QUADRANT_LABELS[r.quadrant], r[7], r[8], r[9],
                   r.answer_text, r.mention_context, r.completed_at, shot]  # fmt: skip

    return pkg.csv(f"{d}answers.csv", header, rows())


def _sources(pkg: _Package, s: Session, brand_id: int, d: str) -> int:
    ids = _customer_answers(brand_id).subquery()
    q = (
        select(AnswerReference.answer_id, AnswerReference.run_date, AnswerReference.ref_index, AnswerReference.title,
               AnswerReference.url, AnswerReference.domain, AnswerReference.site, AnswerReference.is_cited,
               AnswerReference.owner_type)
        .join(ids, (ids.c.id == AnswerReference.answer_id) & (ids.c.run_date == AnswerReference.run_date))
        .order_by(AnswerReference.run_date, AnswerReference.answer_id, AnswerReference.ref_index)
        .execution_options(yield_per=ROWS_PER_YIELD)
    )  # fmt: skip
    return pkg.csv(f"{d}answer_sources.csv", ["回答编号", "日期", "序号", "标题", "链接", "域名", "站点", "是否被引用",
                                               "归属"],
                   ([*r[:8], OWNER_LABELS.get(r.owner_type or "third", "第三方")] for r in s.execute(q)))  # fmt: skip


def _rankings(pkg: _Package, s: Session, brand_id: int, d: str) -> int:
    ids = _customer_answers(brand_id).subquery()
    q = (
        select(AnswerBrandRanking.answer_id, AnswerBrandRanking.run_date, AnswerBrandRanking.brand_name,
               AnswerBrandRanking.rank, AnswerBrandRanking.is_own, AnswerBrandRanking.is_known_competitor)
        .join(ids, (ids.c.id == AnswerBrandRanking.answer_id) & (ids.c.run_date == AnswerBrandRanking.run_date))
        .order_by(AnswerBrandRanking.run_date, AnswerBrandRanking.answer_id, AnswerBrandRanking.rank)
        .execution_options(yield_per=ROWS_PER_YIELD)
    )  # fmt: skip
    return pkg.csv(f"{d}answer_rankings.csv", ["回答编号", "日期", "品牌", "名次", "是否本品", "是否已知竞品"],
                   s.execute(q))  # fmt: skip


def _articles(pkg: _Package, s: Session, brand_id: int, d: str) -> int:
    """已发布的文章（article_url 只登记已发布的链接）：与客户视图「内容效果」同一套统计，时间范围是全部历史。"""
    history: dict[int, list] = {}
    for r in analysis.article_reference_rows(s, brand_id, None, None, metrics.CUSTOMER_TIERS):
        history.setdefault(r.article_url_id, []).append(r)
    rows = []
    for au in s.scalars(select(ArticleUrl).where(ArticleUrl.brand_id == brand_id)
                        .order_by(ArticleUrl.published_at.nulls_last(), ArticleUrl.id)):  # fmt: skip
        h = history.get(au.id, [])
        st = analysis.citation_stats(h, 0)
        ms = analysis.milestones(au.published_at, h)
        rows.append([au.title, au.url, PLATFORM_NAMES.get(au.platform_type or "", au.platform_type), au.published_at,
                     st.referenced, st.cited, st.cited_with_mention, ms.first_referenced, ms.first_cited,
                     ms.first_mention])  # fmt: skip
    header = ["标题", "链接", "平台", "发布时间", "被搜到的回答数", "被引用的回答数", "被引用且带出品牌", "首次被搜到",
              "首次被引用", "首次带出品牌"]  # fmt: skip
    return pkg.csv(f"{d}articles.csv", header, rows)


def _reports(pkg: _Package, s: Session, brand_id: int, d: str, files: _Files) -> int:
    """只含已发布的；PPTX 是发布时存档的那一份（客户拿到的就是它）。"""
    reports = list(s.scalars(select(Report).where(Report.brand_id == brand_id, Report.status == "published")
                             .order_by(Report.period_end, Report.id)))  # fmt: skip
    for r in reports:
        pkg.text(f"{d}reports/{r.id}.md", f"# {r.title}\n\n{r.content_md or ''}")
        if r.pptx_oss_key:
            files.pptx.append((f"{d}reports/{r.id}.pptx", r.pptx_oss_key))
    return pkg.csv(f"{d}reports.csv", ["报告编号", "标题", "周期开始", "周期结束", "发布时间", "数据截取时间",
                                        "正文文件", "PPT 文件"],
                   ([r.id, r.title, r.period_start, r.period_end, r.published_at, r.data_as_of, f"reports/{r.id}.md",
                     f"reports/{r.id}.pptx" if r.pptx_oss_key else ""] for r in reports))  # fmt: skip


def _readme(customer: str, vendor: str, include_screenshots: bool, n: dict[str, int]) -> str:
    today = biz_date()
    shots = ("包含截图（screenshots/ 目录，文件名是回答编号）" if include_screenshots
             else "不含截图（answers.csv 的「截图」列标明哪些回答有截图，需要时可单独导出含截图的版本）")  # fmt: skip
    return f"""{customer} 数据导出

由 {vendor} 于 {today:%Y-%m-%d} 导出（北京时间）。本导出包 7 天内可下载，之后服务端删除。

一、包含的数据
- brands.csv：品牌清单。每个品牌一个目录 brand-<品牌编号>/，内含：
  - aliases.csv 品牌别名；products.csv 产品；competitors.csv 竞品（含别名与域名）；owned_domains.csv 自有内容账号与域名
  - guideline.json 品牌口径（语气、必须包含、禁用语）
  - knowledge.csv 与 knowledge/ 目录：知识库资料清单与每份资料的正文（入库时抽取的文字）
  - questions.csv 监测问题清单
  - answers.csv 监测结果：每条 AI 回答的日期、平台、问题、本品位置、情感、四象限、回答原文与提及上下文；
    提及位置与情感以人工复核后的结果为准
  - answer_sources.csv 每条回答列出的信源（标题、链接、是否被引用、我方 / 竞品 / 第三方）
  - answer_rankings.csv 每条回答里的品牌排名
  - articles.csv 已发布的内容及其被 AI 搜到、引用、带出品牌的情况
  - reports.csv 与 reports/ 目录：已发布的复盘报告（正文与 PPT）
- {shots}
- manifest.json：每个文件的行数、字节数与 SHA-256，可用来核对文件完整

二、数量
品牌 {n["brands"]} 个，知识库资料 {n["knowledge"]} 份，问题 {n["questions"]} 个，回答 {n["answers"]} 条，
信源 {n["sources"]} 条，已发布内容 {n["articles"]} 篇，已发布报告 {n["reports"]} 份，截图 {n["screenshots"]} 张。

三、不在包里的内容
服务方内部的运营与成本数据不在导出范围内，包括：服务费与成本、监测配置、对照组基线、
未发布的稿件与报告、内部审核记录、内部人员信息。

四、文件格式
CSV 为 UTF-8 编码（带 BOM，可直接用 Excel 打开），时间均为北京时间。
"""
