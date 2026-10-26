"""数据保留期与提醒（H-04，M6 第 2 批）：截止日按北京日期算、截止前提醒、截止后每天提醒、不提醒的状态、列表。"""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.timeutil import biz_date, utcnow
from app.db.models import AlertLog, Workspace, WorkspaceExport
from app.db.session import system_session
from app.services import alert_admin, workspaces


@pytest.fixture
def owner(make_user, login):
    return login(make_user([("owner", None)], mfa=True))


def _terminate(ws: int, *, days_ago: int = 0, retain: int = 90, status: str = "terminated", deleted: bool = False):
    with system_session() as s, s.begin():
        w = s.get(Workspace, ws)
        w.status, w.terminated_at, w.data_retain_days = status, utcnow() - timedelta(days=days_ago), retain
        w.data_deleted_at = utcnow() if deleted else None
        return w.name


def test_deadline_uses_beijing_date(make_workspace, client, owner):
    ws = make_workspace()
    with system_session() as s, s.begin():
        w = s.get(Workspace, ws)
        w.status, w.data_retain_days = "terminated", 90
        w.terminated_at = datetime(2026, 10, 24, 17, 0, tzinfo=UTC)  # 北京时间 10-25 01:00
        assert workspaces.retain_until(w).isoformat() == "2027-01-23"  # 10-25 + 90 天
        w.data_retain_days = 0
        assert workspaces.retain_until(w).isoformat() == "2026-10-25"  # 0 = 终止当天就到期
        w.data_deleted_at = utcnow()
        assert workspaces.retain_until(w) is None  # 数据已删除
        w.data_deleted_at, w.status = None, "suspended"
        assert workspaces.retain_until(w) is None  # 还没终止

    other = make_workspace()
    _terminate(other, retain=30)
    body = client.get(f"/api/system/workspaces/{other}", headers=owner).json()
    assert body["retain_days_left"] == 30 and body["retain_until"] == (biz_date() + timedelta(days=30)).isoformat()
    # 终止后改保留天数，截止日跟着变
    patched = client.patch(f"/api/system/workspaces/{other}", headers=owner, json={"data_retain_days": 120}).json()
    assert patched["retain_days_left"] == 120


def _alerts(ids: list[int]) -> list[tuple[int, str, str]]:
    with system_session() as s:
        rows = s.execute(select(AlertLog.workspace_id, AlertLog.level, AlertLog.title)
                         .where(AlertLog.workspace_id.in_(ids)).order_by(AlertLog.id)).all()  # fmt: skip
    return [tuple(r) for r in rows]


def test_reminders_before_and_every_day_after(make_workspace):
    today = biz_date()
    ids = [make_workspace() for _ in range(6)]
    in14, in13, due, over, deleted, suspended = ids
    names = {
        in14: _terminate(in14, retain=14), in13: _terminate(in13, retain=13), due: _terminate(due, retain=0),
        over: _terminate(over, days_ago=3, retain=0), deleted: _terminate(deleted, days_ago=3, retain=0, deleted=True),
        suspended: _terminate(suspended, days_ago=3, retain=0, status="suspended"),
    }  # fmt: skip
    alert_admin.evaluate(today)
    got = _alerts(ids)
    assert (in14, "low", f"{names[in14]} 数据保留期还剩 14 天") in got
    assert (due, "medium", f"{names[due]} 数据保留期今天到期") in got
    assert (over, "medium", f"{names[over]} 数据保留期已过 3 天") in got
    assert not [a for a in got if a[0] in (in13, deleted, suspended)]  # 不在提醒天数上、数据已删、没终止

    alert_admin.evaluate(today + timedelta(days=1))  # 第二天：截止后的每天都再提醒（标题按天变，静默期挡不住）
    again = _alerts([over, due])
    assert (over, "medium", f"{names[over]} 数据保留期已过 4 天") in again
    assert (due, "medium", f"{names[due]} 数据保留期已过 1 天") in again
    with system_session() as s:
        message = s.scalar(select(AlertLog.message).where(AlertLog.workspace_id == over).limit(1))
    assert "不会自动删除" in message


def test_retention_list(make_workspace, client, owner):
    later, sooner, deleted, active = (make_workspace() for _ in range(4))
    _terminate(later, retain=60)
    _terminate(sooner, days_ago=10, retain=5)
    _terminate(deleted, deleted=True)
    with system_session() as s, s.begin():
        s.add(WorkspaceExport(workspace_id=sooner, status="succeeded", download_count=1))
        s.add(WorkspaceExport(workspace_id=later, status="failed"))
    rows = client.get("/api/system/workspaces/retention", headers=owner).json()
    ids = [r["id"] for r in rows]
    assert sooner in ids and later in ids and deleted not in ids and active not in ids
    assert ids.index(sooner) < ids.index(later)  # 截止日早的在前
    by_id = {r["id"]: r for r in rows}
    assert by_id[sooner]["retain_days_left"] == -5
    assert by_id[sooner]["latest_export"]["downloaded"] is True
    assert by_id[later]["latest_export"] == {**by_id[later]["latest_export"], "status": "failed", "downloaded": False}
