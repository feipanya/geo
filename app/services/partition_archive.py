"""旧分区归档（H-04，M6 第 4 批，《开发执行方案》§6 M6 口径 5；《运维手册》§5.3）。

- 只做导出、校验、登记：12 个月以前的分区按客户拆成 JSON 行文件存进对象存储，读回校验后登记一条备份记录。
  删除旧分区（DETACH + DROP）仍由人用迁移角色执行，这里只把 SQL 打印出来
- 按客户拆文件（archive/ws-{客户}/…）：删除客户数据时，它的归档随 workspace_prefixes() 一起删掉
- 每行是数据库生成的 to_jsonb(行)，恢复时用 jsonb_populate_record 原样放回（RESTORE_INSERT，测试按它恢复一遍）
- 审计日志不归档：它是证据、体量小
"""

import gzip
import hashlib
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from itertools import groupby
from pathlib import Path
from typing import Any

from sqlalchemy import select, text

from app.core.logging import get_logger
from app.core.storage import get_storage
from app.core.timeutil import biz_date, month_start, utcnow
from app.db.models import BackupRecord
from app.db.session import system_session
from app.services import alerts
from app.services.maintenance import _PARTITIONS, _month_of

log = get_logger(__name__)

TABLES = ("raw_answer", "answer_reference", "answer_brand_ranking", "answer_keyword_eval", "answer_video",
          "cost_record", "llm_call_log")  # fmt: skip
KEEP_MONTHS = 12
GZ_TYPE = "application/gzip"
# 从归档文件恢复：把 JSON 行导进临时表 restore_rows(doc jsonb) 之后执行（《运维手册》§5.3）
RESTORE_INSERT = (
    "INSERT INTO {table} OVERRIDING SYSTEM VALUE SELECT (jsonb_populate_record(NULL::{table}, doc)).* FROM restore_rows"
)


def archive_key(table: str, month: date, workspace_id: int | None) -> str:
    owner = f"ws-{workspace_id}" if workspace_id is not None else "global"
    return f"archive/{owner}/{table}/{month:%Y%m}.jsonl.gz"


def _next_month(m: date) -> date:
    return month_start(date(m.year + m.month // 12, m.month % 12 + 1, 1))


def due_months(keep_months: int = KEEP_MONTHS, today: date | None = None) -> list[date]:
    """已经建了分区、月份早于「本月往前推 keep_months 个月」的月份，早的在前。"""
    this = month_start(today or biz_date())
    total = this.year * 12 + this.month - 1 - keep_months
    cutoff = date(total // 12, total % 12 + 1, 1)
    with system_session() as s:
        rows = s.execute(_PARTITIONS, {"parents": list(TABLES)}).all()
    months = {_month_of(r.name) for r in rows}
    return sorted(m for m in months if m is not None and m < cutoff)


@dataclass
class TableResult:
    table: str
    month: date
    rows: int
    files: list[dict[str, Any]] = field(default_factory=list)
    skipped: bool = False  # 已归档且行数没变


def _counts(s, table: str, month: date) -> dict[int | None, int]:
    q = text(f"SELECT workspace_id, count(*) FROM {table} WHERE run_date >= :a AND run_date < :b GROUP BY 1")  # noqa: S608
    return {ws: n for ws, n in s.execute(q, {"a": month, "b": _next_month(month)})}


def _latest_record(s, table: str, month: date) -> BackupRecord | None:
    return s.scalar(
        select(BackupRecord)
        .where(BackupRecord.kind == "partition_archive", BackupRecord.status == "succeeded",
               BackupRecord.file_name == f"{table}_{month:%Y%m}")
        .order_by(BackupRecord.id.desc()).limit(1)
    )  # fmt: skip


def _rows(s, table: str, month: date) -> Iterator[tuple[int | None, str]]:
    """按客户排序流式读：(workspace_id, 这一行的 JSON)。经父表按月份范围读，分区裁剪只读这一个分区。"""
    q = text(f"SELECT t.workspace_id, to_jsonb(t)::text FROM {table} t WHERE run_date >= :a AND run_date < :b "  # noqa: S608
             "ORDER BY t.workspace_id NULLS FIRST, t.id")  # fmt: skip
    yield from s.execute(q, {"a": month, "b": _next_month(month)}, execution_options={"yield_per": 2000})


def _sha256(data: bytes | Path) -> str:
    if isinstance(data, Path):
        h = hashlib.sha256()
        with data.open("rb") as f:
            while chunk := f.read(1024 * 1024):
                h.update(chunk)
        return h.hexdigest()
    return hashlib.sha256(data).hexdigest()


def archive_table(table: str, month: date) -> TableResult:
    with system_session() as s:
        expected = _counts(s, table, month)
        prev = _latest_record(s, table, month)
        if prev is not None and (prev.detail or {}).get("rows") == sum(expected.values()):
            return TableResult(table, month, sum(expected.values()), prev.detail.get("files", []), skipped=True)
    started = utcnow()
    result = TableResult(table, month, 0)
    with tempfile.TemporaryDirectory(prefix="partition-archive-") as tmp:
        written: list[tuple[int | None, Path, int]] = []
        with system_session() as s:  # 只写本地文件，不做外部调用
            for ws, group in groupby(_rows(s, table, month), key=lambda r: r[0]):
                path, n = Path(tmp) / f"{'global' if ws is None else ws}.jsonl.gz", 0
                with gzip.open(path, "wt", encoding="utf-8") as out:
                    for _, doc in group:
                        out.write(doc + "\n")
                        n += 1
                written.append((ws, path, n))
        storage = get_storage()
        for ws, path, n in written:
            key = archive_key(table, month, ws)
            digest = _sha256(path)
            storage.put_file(key, path, GZ_TYPE)
            back = b"".join(storage.stream(key))  # 读回校验：字节一致、行数一致
            if _sha256(back) != digest or gzip.decompress(back).count(b"\n") != n:
                raise RuntimeError(f"{key} 读回校验不一致")
            result.files.append({"key": key, "workspace_id": ws, "rows": n, "bytes": path.stat().st_size,
                                 "sha256": digest})  # fmt: skip
            result.rows += n
    with system_session() as s, s.begin():
        recount = _counts(s, table, month)
        by_ws = {f["workspace_id"]: f["rows"] for f in result.files}
        if recount != by_ws:
            raise RuntimeError(f"{table} {month:%Y-%m} 导出期间行数有变化（库里 {recount}，文件 {by_ws}），重新跑一次")
        s.add(BackupRecord(
            kind="partition_archive", status="succeeded", started_at=started, finished_at=utcnow(),
            file_name=f"{table}_{month:%Y%m}", size_bytes=sum(f["bytes"] for f in result.files),
            detail={"table": table, "month": f"{month:%Y-%m}", "rows": result.rows, "files": result.files,
                    "verified": True},
        ))  # fmt: skip
    return result


def drop_sql(month: date) -> str:
    """某个月七张表都归档校验过之后，由人用迁移角色执行的 SQL（geo_app 没有这个权限）。"""
    suffix = f"{month:%Y%m}"
    lines = ["BEGIN;"]
    for t in TABLES:
        lines += [f"ALTER TABLE {t} DETACH PARTITION {t}_{suffix};", f"DROP TABLE {t}_{suffix};"]
    return "\n".join([*lines, "COMMIT;"])


@dataclass
class MonthResult:
    month: date
    tables: list[TableResult]

    @property
    def rows(self) -> int:
        return sum(t.rows for t in self.tables)


def archive(keep_months: int = KEEP_MONTHS, *, dry_run: bool = False, today: date | None = None) -> list[MonthResult]:
    out = []
    for month in due_months(keep_months, today):
        if dry_run:
            with system_session() as s:
                out.append(MonthResult(month, [TableResult(t, month, sum(_counts(s, t, month).values()))
                                               for t in TABLES]))  # fmt: skip
            continue
        out.append(MonthResult(month, [archive_table(t, month) for t in TABLES]))
    fresh = [m for m in out if not dry_run and not all(t.skipped for t in m.tables)]
    if fresh:
        months = "、".join(f"{m.month:%Y-%m}" for m in fresh)
        alerts.raise_alert(
            "partition_archive", alerts.Level.LOW, f"旧分区已归档：{months}",
            "七张表都已导出到对象存储并读回校验。确认无误后按《运维手册》§5.3 用迁移角色删除这些分区"
            "（archive-partitions 的输出里有现成的 SQL）",
        )  # fmt: skip
    return out


def archived_months() -> dict[str, int]:
    """分区页用：已归档校验过的「表_月份」→ 归档时的行数。"""
    with system_session() as s:
        rows = s.execute(
            select(BackupRecord.file_name, BackupRecord.detail)
            .where(BackupRecord.kind == "partition_archive", BackupRecord.status == "succeeded")
            .order_by(BackupRecord.id)
        ).all()  # fmt: skip
    return {name: int((detail or {}).get("rows", 0)) for name, detail in rows}


def describe(results: list[MonthResult]) -> str:
    """CLI 输出：每个月的行数与文件数；全部校验过的月份附删除 SQL。"""
    parts = []
    for m in results:
        files = sum(len(t.files) for t in m.tables)
        skipped = all(t.skipped for t in m.tables)
        parts.append(f"{m.month:%Y-%m}：{m.rows} 行，{files} 个文件{'（已归档过，跳过）' if skipped else ''}")
    return "\n".join(parts)
