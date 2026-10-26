"""A-02：全套迁移可从空库跑通并回滚；迁移与《数据库设计》一致；权限自检通过。"""

import subprocess
import sys
from pathlib import Path

from sqlalchemy import create_engine, text

from tests.conftest import ADMIN_URL, migrate, recreate_database

ROOT = Path(__file__).resolve().parents[2]
ROUNDTRIP_DB = "geo_test_roundtrip"


def _count_objects(database: str) -> int:
    engine = create_engine(ADMIN_URL.set(database=database))
    with engine.connect() as conn:
        n = conn.execute(
            text(
                "SELECT count(*) FROM pg_class WHERE relnamespace = 'public'::regnamespace "
                "AND relkind IN ('r','p','v') AND relname <> 'alembic_version'"
            )
        ).scalar_one()
    engine.dispose()
    return n


def test_upgrade_downgrade_upgrade_roundtrip():
    recreate_database(ROUNDTRIP_DB)
    migrate(ROUNDTRIP_DB)
    assert _count_objects(ROUNDTRIP_DB) > 50
    migrate(ROUNDTRIP_DB, "base", "downgrade")
    assert _count_objects(ROUNDTRIP_DB) == 0
    migrate(ROUNDTRIP_DB)
    assert _count_objects(ROUNDTRIP_DB) > 50


def test_privilege_selfcheck_passes():
    sql = (ROOT / "scripts" / "check_privileges.sql").read_text(encoding="utf-8")
    queries = [q for q in sql.split(";") if "SELECT" in q]
    engine = create_engine(ADMIN_URL.set(database="geo_test"))
    with engine.connect() as conn:
        results = [conn.execute(text(q)).all() for q in queries]
    engine.dispose()
    assert results[0] == [] and results[1] == [] and results[3] == []
    assert results[2] == [(False, False)]


def test_migrations_match_design_doc():
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_doc_sql_sync.py")], capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stdout


def test_query_plan_settings():
    """迁移 017（M7 第 5 批压测）：按品牌查回答的索引；应用的连接总是按实际参数规划，不用通用计划。"""
    from app.db.session import system_session

    engine = create_engine(ADMIN_URL.set(database="geo_test"))
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM pg_indexes WHERE indexname = 'ix_answer_brand'")) == 1
    engine.dispose()
    with system_session() as s:
        assert s.scalar(text("SHOW plan_cache_mode")) == "force_custom_plan"
