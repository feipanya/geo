"""D-01 跨客户总览：可见范围、指标与看板一致、成本权限、异动、健康状态、待办。"""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core.timeutil import biz_date
from app.db.models import Brand, ProviderTask, Question, RawAnswer, Workspace
from app.db.session import system_session
from app.providers import mock
from tests.integration.test_monitoring import DAYS, seeded
from tests.integration.test_pipeline import make_brand

END = DAYS[-1]


@pytest.fixture(autouse=True)
def _clean_mock():
    mock.reset()
    yield
    mock.reset()


@pytest.fixture
def owner(make_user, login):
    return login(make_user([("owner", None)], mfa=True))


def overview(client, headers, end=END):
    resp = client.get(f"/api/admin/overview/cross-workspace?end={end}", headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_scope_and_cost_visibility(client, make_workspace, make_user, login, owner):
    ws1, b1 = seeded(make_workspace)
    ws2, _ = seeded(make_workspace)
    operator = login(make_user([("operator", ws1)]))
    op_view = overview(client, operator)
    assert {r["workspace_id"] for r in op_view["rows"]} == {ws1}  # 只看得到被授权的客户
    assert op_view["rows"][0]["month_cost"] is None and op_view["cost"] is None  # operator 看不到钱
    owner_view = overview(client, owner)
    assert {ws1, ws2} <= {r["workspace_id"] for r in owner_view["rows"]}
    row = next(r for r in owner_view["rows"] if r["workspace_id"] == ws1)
    assert row["month_cost"] is not None and owner_view["cost"]["month_total"] is not None
    # 与单客户看板同一口径
    dash = client.get(f"/api/admin/workspaces/{ws1}/brands/{b1}/monitor/dashboard?end={END}", headers=owner).json()
    assert row["mention_rate"]["x"] == dash["mention_rate"]["x"] and row["sample"] == dash["sample"]
    assert row["avg_rank"] == dash["avg_rank"]
    client_user = login(make_user([("client", ws1)]))
    assert client.get("/api/admin/overview/cross-workspace", headers=client_user).status_code == 403


def test_switcher_lists_accessible_workspaces_with_brands(client, make_workspace, make_user, login, owner):
    ws, bid = make_brand(make_workspace)
    other, _ = make_brand(make_workspace)
    operator = login(make_user([("operator", ws)]))
    mine = client.get("/api/admin/workspaces", headers=operator).json()
    assert [w["id"] for w in mine] == [ws] and mine[0]["brands"] == [{"id": bid, "name": "乐朋塔"}]
    assert mine[0]["roles"] == ["operator"] and mine[0]["can_view_cost"] is False
    assert {ws, other} <= {w["id"] for w in client.get("/api/admin/workspaces", headers=owner).json()}


def _synthetic_answers(ws, bid, qid, start, days, per_day, mentioned):
    with system_session() as s, s.begin():
        for d in range(days):
            for _ in range(per_day):
                s.add(
                    RawAnswer(
                        workspace_id=ws,
                        run_date=start + timedelta(days=d),
                        brand_id=bid,
                        question_id=qid,
                        provider="mock",
                        platform_code="doubao",
                        mode="search",
                        raw_response={},
                        mention_position=1 if mentioned else None,
                    )
                )


def test_significant_drop_is_an_anomaly_and_turns_health_red(client, make_workspace, owner):
    ws, bid = make_brand(make_workspace, questions=1)
    with system_session() as s:
        qid = s.scalar(select(Question.id).where(Question.brand_id == bid))
    _synthetic_answers(ws, bid, qid, END - timedelta(days=13), 7, 6, mentioned=True)  # 前 7 日 42/42
    _synthetic_answers(ws, bid, qid, END - timedelta(days=6), 7, 6, mentioned=False)  # 近 7 日 0/42
    body = overview(client, owner)
    anomaly = next(a for a in body["anomalies"] if a["workspace_id"] == ws)
    assert anomaly["question_id"] == qid and anomaly["mention_rate"]["direction"] == "down"
    assert anomaly["mention_rate"]["change_pp"] == -100.0
    row = next(r for r in body["rows"] if r["workspace_id"] == ws)
    assert row["health"] == "red" and "提及率显著下滑" in row["health_reasons"]


def test_small_samples_never_make_anomalies(client, make_workspace, owner):
    ws, _ = seeded(make_workspace)  # 单问题每窗口只有 6 条回答
    assert all(a["workspace_id"] != ws for a in overview(client, owner)["anomalies"])


def test_health_and_todos(client, make_workspace, owner):
    ws, bid = make_brand(make_workspace, questions=1)  # active，但从没有数据
    with system_session() as s, s.begin():
        s.get(Workspace, ws).service_end = biz_date() + timedelta(days=10)
        qid = s.scalar(select(Question.id).where(Question.brand_id == bid))
        s.add(
            ProviderTask(
                workspace_id=ws,
                brand_id=bid,
                provider="mock",
                consumer_task_id=f"{ws}-fail",
                run_date=biz_date(),
                tier="core",
                batch_seq=1,
                status="dead",
                question_count=1,
                platform_count=1,
                subtask_count=1,
            )
        )
        assert s.get(Brand, bid) is not None and qid
    body = overview(client, owner, end=biz_date())
    row = next(r for r in body["rows"] if r["workspace_id"] == ws)
    assert row["health"] == "red" and any("数据断档" in r for r in row["health_reasons"])
    kinds = {t["kind"] for t in body["todos"] if t["workspace_id"] == ws}
    assert kinds == {"failed_tasks", "service_expiring"} and row["todo_count"] == 2


def test_status_bar_progress_balance_and_scoped_alerts(client, make_workspace, make_user, login, owner):
    from app.services import alerts, finance
    from tests.integration.test_pipeline import run_to_completion

    ws, _ = make_brand(make_workspace, questions=2)
    other, _ = make_brand(make_workspace, questions=1)
    run_to_completion(ws, run_date=biz_date())
    finance.check_balance()
    alerts.raise_alert("task_failure", alerts.Level.HIGH, f"客户 {ws} 的告警", "x", workspace_id=ws)
    alerts.raise_alert("task_failure", alerts.Level.HIGH, f"客户 {other} 的告警", "x", workspace_id=other)
    operator = login(make_user([("operator", ws)]))
    bar = client.get("/api/admin/status-bar", headers=operator).json()
    assert bar["planned"] == 4 and bar["fetched"] == 4 and bar["balance"] is None
    assert {a["title"] for a in bar["alerts"]} == {f"客户 {ws} 的告警"}
    owner_bar = client.get("/api/admin/status-bar", headers=owner).json()
    assert owner_bar["balance"]["amount"] and owner_bar["planned"] >= 4
    assert {f"客户 {ws} 的告警", f"客户 {other} 的告警"} <= {a["title"] for a in owner_bar["alerts"]}


@pytest.mark.parametrize("days", [1, 2])
def test_combined_period_query_matches_separate_totals(make_workspace, days):
    """总览每个品牌只查一次（两期按日期拆开、合计由按问题求和，M7 第 5 批）：与分别查四次的结果逐项相同。"""
    from app.db.session import workspace_session
    from app.services import metrics
    from app.services import overview as ov

    ws, bid = seeded(make_workspace)
    with workspace_session(ws) as s, s.begin():
        f = metrics.Filters(bid, END - timedelta(days=days - 1), END)
        cur_q, prev_q = ov._by_question(s, f)
        assert cur_q and prev_q  # 两期都有数据，比较才有意义
        assert cur_q == metrics.aggregate(s, f, ["question_id"])
        assert prev_q == metrics.aggregate(s, f.shifted(days), ["question_id"])
        assert ov._sum(cur_q) == metrics.total(s, f)
        assert ov._sum(prev_q) == metrics.total(s, f.shifted(days))
