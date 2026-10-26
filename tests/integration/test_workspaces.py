"""H-01 客户列表与状态机、H-02 新建客户（/api/system/workspaces，仅 owner）。"""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.timeutil import biz_date
from app.db.models import AuditLog, Brand, DailyCostSummary, UserWorkspaceRole, Workspace
from app.db.session import system_session
from app.services.monitoring import scheduling
from tests.conftest import uniq
from tests.integration.test_pipeline import make_brand, tasks_of


@pytest.fixture
def owner(make_user, login):
    return login(make_user([("owner", None)], mfa=True))


def _create(client, owner, **extra):
    body = {
        "name": "乐朋塔运动营养", "slug": uniq("lpt"), "industry": "运动营养", "contact_name": "王经理",
        "contact_email": "wang@example.com", "plan_name": "标准版", "monthly_quota": 6000,
        "service_fee": "8000", "service_start": "2026-10-01", "service_end": "2027-09-30", **extra,
    }  # fmt: skip
    return client.post("/api/system/workspaces", headers=owner, json=body)


def test_create_workspace_single_form(client, owner):
    resp = _create(client, owner, quota_action="downgrade")
    assert resp.status_code == 201, resp.text
    ws = resp.json()
    assert ws["status"] == "trial" and ws["service_fee"] == "8000.00" and ws["quota_action"] == "downgrade"
    assert ws["allowed_transitions"] == ["active", "suspended", "terminated"]
    with system_session() as s:
        log = s.scalar(select(AuditLog).where(AuditLog.object_type == "workspace", AuditLog.object_id == str(ws["id"])))
    assert log.action == "config_change" and log.detail["created"]["service_fee"] == "8000.00"


def test_create_validations(client, owner):
    slug = uniq("dup")
    assert _create(client, owner, slug=slug).status_code == 201
    assert _create(client, owner, slug=slug).status_code == 409
    assert _create(client, owner, slug="Bad Slug").status_code == 422
    assert _create(client, owner, service_start="2027-01-01", service_end="2026-01-01").status_code == 422
    assert _create(client, owner, service_fee="-1").status_code == 400
    generated = _create(client, owner, slug=None).json()["slug"]
    assert generated.startswith("ws-")


def test_list_shows_usage_brands_and_accounts(client, owner, make_user):
    ws = _create(client, owner).json()["id"]
    make_user([("operator", ws)])
    make_user([("client", ws)])
    today = biz_date()
    with system_session() as s, s.begin():
        s.add(Brand(workspace_id=ws, name="品牌一"))
        s.add(DailyCostSummary(workspace_id=ws, stat_date=today.replace(day=1), source="geo_api", call_count=120,
                               total_amount=Decimal("10.8000")))  # fmt: skip
        s.add(DailyCostSummary(workspace_id=ws, stat_date=today.replace(day=1), source="llm", call_count=3,
                               total_amount=Decimal("0.5000")))  # fmt: skip
    row = next(w for w in client.get("/api/system/workspaces", headers=owner).json() if w["id"] == ws)
    assert row["brand_count"] == 1 and row["account_count"] == 2
    assert row["month_calls"] == 120 and row["month_cost"] == "11.3000"  # 检测次数只算 geo_api，消耗含 LLM


def test_status_machine(client, owner):
    ws = _create(client, owner).json()["id"]
    url = f"/api/system/workspaces/{ws}/status"
    assert client.post(url, headers=owner, json={"status": "active"}).json()["status"] == "active"
    bad = client.post(url, headers=owner, json={"status": "archived"})
    assert bad.status_code == 409 and bad.json()["detail"]["allowed"] == ["suspended", "terminated"]
    with system_session() as s:
        assert s.get(Workspace, ws).terminated_at is None
    assert client.post(url, headers=owner, json={"status": "terminated", "reason": "合同到期"}).status_code == 200
    with system_session() as s:  # 数据保留期从终止这一刻算起（M6，H-04）
        w = s.get(Workspace, ws)
        assert w.terminated_at is not None and w.terminated_at == w.updated_at
    # 已终止 → 已归档只能由删除客户数据的任务完成（M6，test_data_purge.py），状态接口不再允许
    assert client.get(f"/api/system/workspaces/{ws}", headers=owner).json()["allowed_transitions"] == []
    bad = client.post(url, headers=owner, json={"status": "archived"})
    assert bad.status_code == 409 and bad.json()["detail"]["allowed"] == []
    with system_session() as s, s.begin():
        s.get(Workspace, ws).status = "archived"
    assert all(w["id"] != ws for w in client.get("/api/system/workspaces", headers=owner).json())
    listed = client.get("/api/system/workspaces?include_archived=true", headers=owner).json()
    assert any(w["id"] == ws and w["status"] == "archived" for w in listed)


def test_patch_updates_and_audits_diff(client, owner):
    ws = _create(client, owner).json()["id"]
    resp = client.patch(
        f"/api/system/workspaces/{ws}",
        headers=owner,
        json={"monthly_quota": 8000, "service_fee": "9500.5", "name": None},
    )
    assert resp.status_code == 200
    assert resp.json()["monthly_quota"] == 8000 and resp.json()["service_fee"] == "9500.50"
    assert resp.json()["name"] == "乐朋塔运动营养"  # 名称传 null 视为不改
    with system_session() as s:
        diffs = [
            r.detail
            for r in s.scalars(select(AuditLog).where(AuditLog.object_id == str(ws)))
            if "created" not in r.detail
        ]
    assert diffs == [{"monthly_quota": [6000, 8000], "service_fee": ["8000.00", "9500.5"]}]
    bad = client.patch(f"/api/system/workspaces/{ws}", headers=owner, json={"service_end": "2026-01-01"})
    assert bad.status_code == 422
    assert client.patch("/api/system/workspaces/999999", headers=owner, json={"note": "x"}).status_code == 404


def test_suspended_workspace_is_not_enqueued(make_workspace):
    ws, _ = make_brand(make_workspace)
    from app.services import workspaces
    from app.services.audit import CLI_ACTOR

    workspaces.change_status(ws, "suspended", CLI_ACTOR)
    scheduling.enqueue("core", date(2026, 10, 20), workspace_id=ws)
    assert tasks_of(ws) == []
    workspaces.change_status(ws, "active", CLI_ACTOR)
    scheduling.enqueue("core", date(2026, 10, 20), workspace_id=ws)
    assert len(tasks_of(ws)) == 1


def test_non_owner_cannot_manage_workspaces(client, make_workspace, make_user, login):
    ws = make_workspace()
    operator = login(make_user([("operator", ws)]))
    assert client.get("/api/system/workspaces", headers=operator).status_code == 403
    assert (
        client.post(f"/api/system/workspaces/{ws}/status", headers=operator, json={"status": "active"}).status_code
        == 403
    )
    with system_session() as s:
        assert s.scalar(select(UserWorkspaceRole.role).where(UserWorkspaceRole.workspace_id == ws)) == "operator"
