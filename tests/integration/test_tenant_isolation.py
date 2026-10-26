"""A-09 / A-11：绕过应用层直接用 geo_app 连接，也无法跨租户读写、无法篡改审计日志。"""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.db.models import Brand, Workspace
from app.db.session import get_engine, system_session, workspace_session


@pytest.fixture
def two_workspaces(make_workspace):
    a, b = make_workspace(), make_workspace()
    with system_session() as s, s.begin():
        s.add_all([Brand(workspace_id=a, name="A 品牌"), Brand(workspace_id=b, name="B 品牌")])
    return a, b


def test_workspace_session_sees_only_its_own_rows(two_workspaces):
    a, b = two_workspaces
    with workspace_session(a) as s, s.begin():
        assert {r.workspace_id for r in s.query(Brand)} == {a}
        assert {w.id for w in s.query(Workspace)} == {a}  # workspace 表本身也隔离


def test_cannot_insert_into_other_workspace(two_workspaces):
    a, b = two_workspaces
    with pytest.raises(DBAPIError, match="row-level security"), workspace_session(a) as s, s.begin():
        s.add(Brand(workspace_id=b, name="越权写入"))


def test_cross_tenant_foreign_key_rejected(two_workspaces):
    """复合外键：RLS 拦不住外键引用，数据库层直接拒绝（《数据库设计》§3.4）。"""
    a, b = two_workspaces
    with system_session() as s:
        b_brand = s.query(Brand).filter_by(workspace_id=b).first().id
    with pytest.raises(IntegrityError), workspace_session(a) as s, s.begin():
        s.execute(
            text("INSERT INTO brand_alias (workspace_id, brand_id, alias) VALUES (:a, :bb, 'x')"),
            {"a": a, "bb": b_brand},
        )


def test_session_without_tenant_context_refuses_to_run():
    from sqlalchemy.orm import Session

    with pytest.raises(RuntimeError, match="租户上下文"), Session(bind=get_engine()) as s, s.begin():
        s.execute(text("SELECT 1"))


def test_direct_partition_access_denied():
    with pytest.raises(DBAPIError, match="permission denied"), system_session() as s, s.begin():
        # 只取表本身（relkind='r'）：同名前缀的还有索引，pg_class 的物理顺序会变
        sql = "SELECT relname FROM pg_class WHERE relname LIKE 'raw_answer_2%' AND relkind = 'r' ORDER BY 1 LIMIT 1"
        part = s.execute(text(sql)).scalar()
        s.execute(text(f"SELECT count(*) FROM {part}"))


@pytest.mark.parametrize("stmt", ["UPDATE audit_log SET action = 'x'", "DELETE FROM audit_log"])
def test_audit_log_is_append_only(stmt):
    with pytest.raises(DBAPIError, match="permission denied"), system_session() as s, s.begin():
        s.execute(text(stmt))


def test_non_owner_context_cannot_modify_workspace(two_workspaces):
    """workspace 表的 WITH CHECK 只允许 owner 上下文改客户记录。"""
    a, _ = two_workspaces
    with pytest.raises(DBAPIError, match="row-level security"), workspace_session(a) as s, s.begin():
        s.execute(text("UPDATE workspace SET name = 'hacked' WHERE id = :a"), {"a": a})


def test_every_tenant_table_forces_rls():
    """010 的 RLS 循环只覆盖迁移当时已有的表：之后新建的租户表（如 014 的 article_review）必须自己开，漏了这里失败。"""
    with get_engine().connect() as conn:
        missing = conn.execute(text("""
            SELECT c.relname FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'workspace_id' AND NOT a.attisdropped
            WHERE n.nspname = 'public' AND c.relkind IN ('r','p') AND NOT c.relispartition
              AND NOT (c.relrowsecurity AND c.relforcerowsecurity)
        """)).scalars().all()  # fmt: skip
    assert missing == []
