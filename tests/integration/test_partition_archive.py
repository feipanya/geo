"""旧分区归档（H-04，M6 第 4 批）：按客户拆文件、读回校验、登记、重复跑跳过、补写后重导；执行打印出的删除 SQL 后
按 RESTORE_INSERT 从归档文件恢复，与原数据逐行一致——没验证过恢复的归档不算归档。

测试库里没有 12 个月以前的分区：用迁移角色建一个 14 个月前的，用完删掉（共用一个库，全局数据都清理）。
"""

import gzip
import json
from datetime import date, timedelta

import pytest
from sqlalchemy import create_engine, delete, select, text

from app.config import get_settings
from app.core.storage import get_storage
from app.core.timeutil import biz_date
from app.db.models import AlertLog, BackupRecord
from app.db.session import system_session
from app.services import partition_archive as pa


def _months_ago(n: int) -> date:
    total = biz_date().year * 12 + biz_date().month - 1 - n
    return date(total // 12, total % 12 + 1, 1)


def _admin(sql: str, **params) -> None:
    """建、删分区要迁移角色（父表 owner），与 create_partitions / 《运维手册》§5.3 同一条路。"""
    engine = create_engine(get_settings().migration_database_url.get_secret_value())
    try:
        with engine.begin() as conn:
            conn.execute(text(sql), params)
    finally:
        engine.dispose()


ANSWER_SQL = text(
    "INSERT INTO raw_answer (workspace_id, run_date, brand_id, question_id, provider, platform_code, mode, answer_text,"
    " search_keywords, cost, raw_response, probe_ip) VALUES (:ws, :d, 1, 1, 'mock', 'doubao', 'search', :t,"
    " ARRAY['k1','k2'], 0.1234, CAST(:raw AS jsonb), '10.0.0.1') RETURNING id"
)
REF_SQL = text(
    "INSERT INTO answer_reference (workspace_id, run_date, answer_id, url, url_normalized, domain)"
    " VALUES (:ws, :d, :a, 'https://e.com/x', 'https://e.com/x', 'e.com')"
)
COST_SQL = text("INSERT INTO cost_record (workspace_id, run_date, source, amount) VALUES (:ws, :d, 'geo_api', 0.18)")
RAW = json.dumps({"x": [1, {"y": "中文"}]})


def _insert_answer(ws: int, day: date, n: int = 1) -> None:
    with system_session() as s, s.begin():
        for i in range(n):
            body = f'回答 {i}\n带换行与"引号"'
            aid = s.scalar(ANSWER_SQL, {"ws": ws, "d": day, "t": body, "raw": RAW})
            s.execute(REF_SQL, {"ws": ws, "d": day, "a": aid})
            s.execute(COST_SQL, {"ws": ws, "d": day})


def _snapshot(table: str, month: date) -> list[str]:
    with system_session() as s:
        q = text(f"SELECT to_jsonb(t)::text FROM {table} t WHERE run_date >= :a AND run_date < :b ORDER BY id")
        return list(s.scalars(q, {"a": month, "b": pa._next_month(month)}))


@pytest.fixture
def old_month(make_workspace):
    month = _months_ago(14)
    _admin("SELECT create_monthly_partitions(:d)", d=month)
    a, b = make_workspace(), make_workspace()
    _insert_answer(a, month + timedelta(days=3), n=2)
    _insert_answer(b, month + timedelta(days=9))
    with system_session() as s, s.begin():  # 系统级的大模型调用：没有客户
        s.execute(text("INSERT INTO llm_call_log (run_date, workspace_id, task_type) VALUES (:d, NULL, 'classify')"),
                  {"d": month})  # fmt: skip
    yield month, a, b
    suffix = f"{month:%Y%m}"
    _admin("; ".join(f"DROP TABLE IF EXISTS {t}_{suffix}" for t in (*pa.TABLES, "audit_log")))
    storage = get_storage()
    for owner in (f"ws-{a}", f"ws-{b}", "global"):
        storage.delete(list(storage.list_keys(f"archive/{owner}/")))
    with system_session() as s, s.begin():
        s.execute(delete(BackupRecord).where(BackupRecord.kind == "partition_archive"))
        s.execute(delete(AlertLog).where(AlertLog.title.like("旧分区已归档%")))


def _lines(key: str) -> list[dict]:
    return [json.loads(x) for x in gzip.decompress(get_storage().read(key)).decode().splitlines()]


def test_archive_by_customer_verify_and_register(old_month, client, make_user, login):
    month, a, b = old_month
    assert month in pa.due_months(12) and month not in pa.due_months(15)
    dry = pa.archive(12, dry_run=True)
    assert next(m for m in dry if m.month == month).rows == 10  # 3 回答 + 3 信源 + 3 成本 + 1 次大模型调用
    with system_session() as s:
        assert not s.scalar(select(BackupRecord.id).where(BackupRecord.kind == "partition_archive"))  # 试跑不写

    result = next(m for m in pa.archive(12) if m.month == month)
    by_table = {t.table: t for t in result.tables}
    assert (by_table["raw_answer"].rows, by_table["llm_call_log"].rows, by_table["answer_video"].rows) == (3, 1, 0)
    rows_a = _lines(pa.archive_key("raw_answer", month, a))
    assert len(rows_a) == 2 and {r["workspace_id"] for r in rows_a} == {a}
    assert rows_a[0]["search_keywords"] == ["k1", "k2"] and rows_a[0]["raw_response"] == {"x": [1, {"y": "中文"}]}
    assert len(_lines(pa.archive_key("raw_answer", month, b))) == 1
    assert len(_lines(pa.archive_key("llm_call_log", month, None))) == 1  # 没有客户的放 global

    with system_session() as s:
        recs = {r.file_name: r for r in s.scalars(select(BackupRecord).where(BackupRecord.kind == "partition_archive"))}
    assert set(recs) == {f"{t}_{month:%Y%m}" for t in pa.TABLES}
    raw = recs[f"raw_answer_{month:%Y%m}"].detail
    assert raw["verified"] and raw["rows"] == 3 and {f["workspace_id"] for f in raw["files"]} == {a, b}

    headers = login(make_user([("owner", None)], mfa=True))
    listed = client.get("/api/system/partitions", headers=headers).json()
    parts = {x["name"]: x for p in listed for x in p["partitions"]}
    assert parts[f"raw_answer_{month:%Y%m}"]["archived_rows"] == 3

    again = next(m for m in pa.archive(12) if m.month == month)
    assert all(t.skipped for t in again.tables)  # 重复跑不重复导
    _insert_answer(a, month + timedelta(days=20))  # 有补写进旧分区的数据：重新导出、再登记
    third = {t.table: t for t in next(m for m in pa.archive(12) if m.month == month).tables}
    assert not third["raw_answer"].skipped and third["raw_answer"].rows == 4 and third["answer_video"].skipped
    assert len(_lines(pa.archive_key("raw_answer", month, a))) == 3


def test_drop_then_restore_from_archive(old_month):
    month, a, b = old_month
    before = {t: _snapshot(t, month) for t in pa.TABLES}
    pa.archive(12)
    sql = pa.drop_sql(month)
    assert sql.startswith("BEGIN;") and f"DETACH PARTITION raw_answer_{month:%Y%m};" in sql
    _admin(sql)  # 打印出的删除 SQL 能原样执行
    with system_session() as s:
        assert not s.scalar(text("SELECT to_regclass(:n)"), {"n": f"raw_answer_{month:%Y%m}"})

    _admin("SELECT create_monthly_partitions(:d)", d=month)  # 恢复：迁移角色重建分区 → 导入 JSON 行 → RESTORE_INSERT
    storage = get_storage()
    for table in pa.TABLES:
        docs = [line for owner in (f"ws-{a}", f"ws-{b}", "global")
                for key in storage.list_keys(f"archive/{owner}/{table}/")
                for line in gzip.decompress(storage.read(key)).decode().splitlines()]  # fmt: skip
        with system_session() as s, s.begin():
            s.execute(text("CREATE TEMP TABLE restore_rows (doc jsonb) ON COMMIT DROP"))
            for doc in docs:
                s.execute(text("INSERT INTO restore_rows (doc) VALUES (CAST(:d AS jsonb))"), {"d": doc})
            s.execute(text(pa.RESTORE_INSERT.format(table=table)))
    assert {t: _snapshot(t, month) for t in pa.TABLES} == before  # 逐行一致（含 id、数组、JSON、IP、金额）


def test_mismatched_read_back_is_not_registered(old_month, monkeypatch):
    """读回的文件与写出的不一致（上传被截断、存储出错）：抛错、不登记——没有登记就不会打印删除 SQL。"""
    month, _, _ = old_month
    storage = get_storage()
    real = storage.stream
    monkeypatch.setattr(type(storage), "stream", lambda self, key: iter([b"".join(real(key))[:-1]]))
    with pytest.raises(RuntimeError, match="读回校验不一致"):
        pa.archive_table("raw_answer", month)
    with system_session() as s:
        assert not s.scalar(select(BackupRecord.id).where(BackupRecord.file_name == f"raw_answer_{month:%Y%m}"))
