"""M3 第 5 批：系统管理（仅 owner）。任务与队列（H-07 – H-09）、告警规则与每日评估（H-10）、
数据源与单价（H-11）、口径变更登记（H-12）、系统健康（H-18）、字典（H-19）、成本 / 服务费占比（C-08）、大模型用量。

改全局表（单价表、平台字典、系统设置）的测试都在 finally 里还原。非 owner 一律 403 由 tests/security 枚举覆盖。
"""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import delete, func, select, update

from app.core.timeutil import biz_date
from app.db.models import (
    AlertLog,
    AlertRule,
    AuditLog,
    DailyCostSummary,
    PlatformDict,
    PriceTable,
    ProviderTask,
    RawAnswer,
    SystemSetting,
    Workspace,
)
from app.db.session import system_session
from app.llm import gateway
from app.providers import mock
from app.providers.base import TaskStatus
from app.services import alert_admin, alerts, settings_store, system_admin
from app.services.monitoring import scheduling, submit
from tests.integration.test_llm_gateway import prompts_synced  # noqa: F401  fixture
from tests.integration.test_pipeline import RUN, make_brand, run_to_completion, tasks_of

S = "/api/system"


@pytest.fixture(autouse=True)
def _clean():
    mock.reset()
    yield
    mock.reset()


@pytest.fixture
def owner(make_user, login):
    return login(make_user([("owner", None)], mfa=True))


def audit_actions(object_type):
    with system_session() as s:
        return list(s.scalars(select(AuditLog.action).where(AuditLog.object_type == object_type)))


def titles(ws):
    with system_session() as s:
        return list(s.scalars(select(AlertLog.title).where(AlertLog.workspace_id == ws).order_by(AlertLog.id)))


# ---- 任务与队列（H-07 – H-09） --------------------------------------------------------------------


def test_failed_task_shows_up_and_retry_fetches_the_rest(client, make_workspace, owner):
    ws, bid = make_brand(make_workspace, questions=2)
    mock.register_scenario(f"{ws}-", mock.MockScenario(fail_platforms=frozenset({"deepseek"})))
    run_to_completion(ws)
    [task] = tasks_of(ws)
    assert task.status == "partial_completed"

    day = client.get(f"{S}/tasks?run_date={RUN}", headers=owner).json()
    mine = {b["platform_code"]: b for b in day["breakdown"] if b["workspace_id"] == ws}
    assert (mine["doubao"]["completed"], mine["deepseek"]["failed"]) == (2, 2)
    failed = [t for t in client.get(f"{S}/tasks/failed?days=30", headers=owner).json() if t["workspace_id"] == ws]
    assert [(t["id"], t["status"], t["failed_subtasks"]) for t in failed] == [(task.id, "partial_completed", 2)]
    assert failed[0]["brand_name"] == "乐朋塔" and failed[0]["actual_cost"] == "0.1800"

    mock.reset()  # 供应商那边恢复了
    r = client.post(f"{S}/tasks/{task.id}/retry", headers=owner).json()
    assert r["action"] == "repoll"  # 已拿到供应商任务号：重新拉取，不重复提交
    [task] = tasks_of(ws)
    assert task.status == "completed"
    assert not [t for t in client.get(f"{S}/tasks/failed?days=30", headers=owner).json() if t["workspace_id"] == ws]
    again = client.post(f"{S}/tasks/retry-batch", headers=owner, json={"task_ids": [task.id, task.id]}).json()
    assert [x["action"] for x in again] == ["already_completed"]  # 重复的 id 只处理一次
    assert client.post(f"{S}/tasks/999999999/retry", headers=owner).status_code == 404
    assert "config_change" in audit_actions("provider_task")


def test_pending_timeout_and_queue_stats(client, make_workspace, owner):
    ws, _ = make_brand(make_workspace, questions=1)
    mock.register_scenario(f"{ws}-", mock.MockScenario(poll_status=TaskStatus.PROCESSING))
    [tid] = scheduling.enqueue("core", RUN, workspace_id=ws).created_task_ids
    assert submit.submit_task(tid) is submit.Outcome.SUBMITTED
    with system_session() as s, s.begin():
        s.execute(update(ProviderTask).where(ProviderTask.id == tid).values(timeout_at=func.now() - timedelta(hours=1)))
    rows = client.get(f"{S}/tasks/pending-timeout", headers=owner).json()
    assert tid in [t["id"] for t in rows]
    stats = client.get(f"{S}/queue/stats", headers=owner).json()
    assert stats["overdue"] >= 1 and stats["in_flight"].get("submitted", 0) >= 1


def test_manual_enqueue_runs_now_and_is_audited(client, make_workspace, owner):
    ws, bid = make_brand(make_workspace, questions=1)
    body = {"ws_id": ws, "brand_id": bid, "tier": "core", "run_date": str(RUN)}
    first = client.post(f"{S}/tasks/enqueue", headers=owner, json=body).json()
    second = client.post(f"{S}/tasks/enqueue", headers=owner, json=body).json()
    assert first["created"] == second["created"] == 1  # 手动补跑不看频率，每次都是新的 -m{n}
    ids = [t.consumer_task_id for t in tasks_of(ws)]
    assert len(ids) == 2 and all("-m" in i for i in ids)
    assert all(t.status == "submitted" for t in tasks_of(ws))  # 已交给 Worker 提交
    with system_session() as s:
        assert s.scalar(select(func.count()).select_from(AuditLog).where(
            AuditLog.workspace_id == ws, AuditLog.action == "monitor_run_now")) == 2  # fmt: skip


# ---- 告警规则（H-10） -----------------------------------------------------------------------------


def test_alert_rule_overrides_validation_and_disable(client, make_workspace, owner):
    ws = make_workspace()
    body = client.get(f"{S}/alert-rules", headers=owner).json()
    assert {t["rule_type"] for t in body["types"]} == set(alert_admin.THRESHOLDS)
    assert {r["rule_type"] for r in body["rules"] if r["workspace_id"] is None} == set(alert_admin.THRESHOLDS)
    assert "min_z" in next(t for t in body["types"] if t["rule_type"] == "mention_drop")["fields"]

    new = {"rule_type": "task_failure", "workspace_id": ws, "threshold": {"rate": 0.2}, "channels": ["feishu"]}
    assert client.post(f"{S}/alert-rules", headers=owner, json={**new, "threshold": {"rate": 2}}).status_code == 422
    typo = {**new, "threshold": {"rate": 0.2, "x": 1}}
    assert client.post(f"{S}/alert-rules", headers=owner, json=typo).status_code == 422  # 拼错的键不能悄悄被忽略
    assert client.post(f"{S}/alert-rules", headers=owner, json={**new, "channels": ["sms"]}).status_code == 422
    rule = client.post(f"{S}/alert-rules", headers=owner, json=new).json()
    assert rule["workspace_id"] == ws and rule["threshold"] == {"rate": 0.2}
    assert client.post(f"{S}/alert-rules", headers=owner, json=new).status_code == 409  # 同一客户同类型只能一条
    assert alerts.threshold("task_failure", ws) == {"rate": 0.2}  # 客户级覆盖全局

    # 停用后不再记录与推送；critical 不受影响
    patched = client.patch(f"{S}/alert-rules/{rule['id']}", headers=owner, json={"is_active": False}).json()
    assert patched["is_active"] is False
    assert alerts.raise_alert("task_failure", alerts.Level.HIGH, f"停用测试 {ws}", "x", workspace_id=ws) is None
    assert alerts.raise_alert("task_failure", alerts.Level.CRITICAL, f"严重 {ws}", "x", workspace_id=ws) is not None
    assert titles(ws) == [f"严重 {ws}"]

    global_rule = next(r for r in body["rules"] if r["workspace_id"] is None and r["rule_type"] == "disk")
    assert client.delete(f"{S}/alert-rules/{global_rule['id']}", headers=owner).status_code == 409  # 全局只能停用
    assert client.delete(f"{S}/alert-rules/{rule['id']}", headers=owner).status_code == 204
    assert client.patch(f"{S}/alert-rules/{rule['id']}", headers=owner, json={"is_active": True}).status_code == 404
    assert {"config_change", "delete"} <= set(audit_actions("alert_rule"))

    logs = client.get(f"{S}/alert-logs?workspace_id={ws}", headers=owner).json()
    assert [(x["title"], x["level"]) for x in logs] == [(f"严重 {ws}", "critical")]


def test_daily_evaluation_raises_metric_alerts(make_workspace):
    ws, bid = make_brand(make_workspace, questions=3)  # 每天 6 条回答，7 天 42 条 ≥ 30
    end = date(2026, 10, 14)  # 检测结果表按月分区，测试库只建了本月起的分区
    days = [end - timedelta(days=i) for i in range(13, -1, -1)]
    for d in days:
        run_to_completion(ws, run_date=d)
    with system_session() as s, s.begin():
        s.execute(update(RawAnswer).where(RawAnswer.workspace_id == ws, RawAnswer.run_date < days[7])
                  .values(mention_position=1, sentiment="positive"))  # fmt: skip
        s.execute(update(RawAnswer).where(RawAnswer.workspace_id == ws, RawAnswer.run_date >= days[7])
                  .values(mention_position=None, sentiment=None))  # fmt: skip
        s.execute(update(RawAnswer).where(RawAnswer.workspace_id == ws, RawAnswer.run_date == end)
                  .values(mention_position=2, sentiment="negative"))  # fmt: skip
        s.get(Workspace, ws).service_end = biz_date() + timedelta(days=7)
        s.add(AlertRule(workspace_id=ws, rule_type="negative_spike", threshold={"min_new": 6}, channels=["wecom"]))
    report = alert_admin.evaluate()
    assert report.checked_brands >= 1 and report.raised >= 4
    got = titles(ws)
    name = f"{workspace_name(ws)} / 乐朋塔"
    assert f"{name} 提及率显著下滑" in got
    assert f"{name} {end} 新增 6 条负面回答" in got
    assert f"{name} 被「竞品甲」反超" in got
    assert any(t.endswith("服务期还剩 7 天") for t in got)
    alert_admin.evaluate()
    assert titles(ws) == got  # 静默期内不重复推送


def workspace_name(ws):
    with system_session() as s:
        return s.get(Workspace, ws).name


# ---- 数据源、单价、口径变更、字典（H-11、H-12、H-19） --------------------------------------------------


def test_provider_capabilities_prices_and_measurement(client, make_workspace, owner):
    ws, _ = make_brand(make_workspace, questions=1)
    run_to_completion(ws)
    mock.set_missing_fields({"sentiment"})
    p = client.get(f"{S}/providers?days=30", headers=owner).json()
    fields = {f["field"]: f for f in p["fields"]}
    assert p["name"] == "mock" and fields["mention_position"]["provided"]
    assert not fields["sentiment"]["provided"] and fields["sentiment"]["llm_filled"]  # 缺失由本地模型补算
    assert fields["videos"]["provided"] and not fields["videos"]["llm_filled"]  # 其余照常
    doubao = next(h for h in p["health"] if h["platform_code"] == "doubao")
    assert doubao["completed"] >= 1 and doubao["success_rate"].endswith(f"/{doubao['completed'] + doubao['failed']}")
    audited = len(audit_actions("price_table"))
    try:
        rows = client.get(f"{S}/price-table", headers=owner).json()
        row = next(r for r in rows if (r["platform_code"], r["mode"]) == ("doubao", "search"))
        assert row["is_default"] and row["unit_price"] == "0.0900"
        bad = {"items": [{"platform_code": "nope", "mode": "search", "unit_price": "0.1"}]}
        assert client.put(f"{S}/price-table", headers=owner, json=bad).status_code == 422
        put = {"items": [{"platform_code": "doubao", "mode": "search", "unit_price": "0.1200", "note": "供应商调价"}]}
        rows = client.put(f"{S}/price-table", headers=owner, json=put).json()
        row = next(r for r in rows if (r["platform_code"], r["mode"]) == ("doubao", "search"))
        assert (row["unit_price"], row["is_default"], row["note"]) == ("0.1200", False, "供应商调价")

        job = client.post(f"{S}/providers/measure-price", headers=owner,
                          json={"platforms": ["doubao"], "modes": ["search"]})  # fmt: skip
        assert job.status_code == 202
        state = client.get(f"/api/admin/tasks/{job.json()['task_id']}", headers=owner).json()
        assert state["job_type"] == "price_measure" and state["status"] == "succeeded"
        assert state["result"]["measured"] == [{"platform": "doubao", "mode": "search", "price": "0.0900"}]
        row = next(r for r in client.get(f"{S}/price-table", headers=owner).json()
                   if (r["platform_code"], r["mode"]) == ("doubao", "search"))  # fmt: skip
        assert row["unit_price"] == "0.0900" and row["measured_at"]  # 实测结果覆盖手工值
        assert len(audit_actions("price_table")) == audited + 2  # 手工修改、实测各一条
        assert client.post(f"{S}/providers/measure-price", headers=owner,
                           json={"platforms": ["nope"]}).status_code == 422  # fmt: skip
    finally:
        with system_session() as s, s.begin():
            s.execute(delete(PriceTable).where(PriceTable.provider == "mock"))


def test_metric_breaks_feed_trend_chart(client, make_workspace, owner):
    ws, bid = make_brand(make_workspace, questions=1)
    run_to_completion(ws)
    try:
        body = {"date": str(RUN), "label": "提及判定升级为只认品牌全称"}
        assert client.post(f"{S}/metric-breaks", headers=owner, json=body).status_code == 201
        assert client.post(f"{S}/metric-breaks", headers=owner, json=body).status_code == 409
        [item] = client.get(f"{S}/metric-breaks", headers=owner).json()
        assert item["label"] == body["label"] and item["created_by"]
        trends = client.get(f"/api/admin/workspaces/{ws}/brands/{bid}/monitor/trends?end={RUN}&days=7",
                            headers=owner).json()  # fmt: skip
        assert {"run_date": str(RUN), "kind": "metric_change", "before": [], "after": [],
                "label": body["label"]} in trends["breaks"]  # fmt: skip
        assert client.delete(f"{S}/metric-breaks/{RUN}", headers=owner).status_code == 204
        assert client.delete(f"{S}/metric-breaks/{RUN}", headers=owner).status_code == 404
    finally:
        settings_store.delete(settings_store.METRIC_BREAKS)


def test_dictionaries(client, owner):
    audited = len(audit_actions("dict")), len(audit_actions("platform_dict"))
    try:
        new = {"code": "newplat", "name": "新平台", "is_enabled": False}
        assert client.post(f"{S}/dicts/platforms", headers=owner, json={**new, "code": "Bad-Code"}).status_code == 400
        assert client.post(f"{S}/dicts/platforms", headers=owner, json=new).status_code == 201
        assert client.post(f"{S}/dicts/platforms", headers=owner, json=new).status_code == 409
        out = client.patch(f"{S}/dicts/platforms/newplat", headers=owner, json={"is_enabled": True, "sort_order": 5})
        assert out.json()["is_enabled"] is True and out.json()["sort_order"] == 5
        assert client.patch(f"{S}/dicts/platforms/nope", headers=owner, json={"name": "x"}).status_code == 404
        assert "newplat" in [p["code"] for p in client.get(f"{S}/dicts/platforms", headers=owner).json()]

        dup = {"items": [{"code": "110000", "name": "北京"}, {"code": "110000", "name": "北京市"}]}
        assert client.put(f"{S}/dicts/regions", headers=owner, json=dup).status_code == 400
        regions = {"items": [{"code": "110000", "name": "北京"}, {"code": "310000", "name": "上海"}]}
        assert client.put(f"{S}/dicts/regions", headers=owner, json=regions).json() == regions["items"]
        assert client.get(f"{S}/dicts/regions", headers=owner).json() == regions["items"]
        industries = {"items": ["运动营养", " 运动营养 ", "母婴"]}
        got = client.put(f"{S}/dicts/industries", headers=owner, json=industries).json()
        assert got == ["运动营养", "母婴"] == client.get(f"{S}/dicts/industries", headers=owner).json()
        assert (len(audit_actions("dict")), len(audit_actions("platform_dict"))) == (audited[0] + 2, audited[1] + 2)
    finally:
        with system_session() as s, s.begin():
            s.execute(delete(PlatformDict).where(PlatformDict.code == "newplat"))
            s.execute(delete(SystemSetting).where(SystemSetting.key.in_(
                [system_admin.DICT_REGIONS, system_admin.DICT_INDUSTRIES])))  # fmt: skip


# ---- 成本占比（C-08）、大模型、健康（H-18） ----------------------------------------------------------


def test_cost_summary_flags_losing_clients(client, make_workspace, owner):
    loss, thin, nofee = make_workspace(), make_workspace(), make_workspace()
    sept = date(2026, 9, 10)
    with system_session() as s, s.begin():
        for ws, fee, geo, llm in ((loss, "100", "90", "20"), (thin, "100", "50", "5"), (nofee, None, "10", "0")):
            s.get(Workspace, ws).service_fee = None if fee is None else Decimal(fee)
            s.add(DailyCostSummary(workspace_id=ws, stat_date=sept, source="geo_api", call_count=10,
                                   total_amount=Decimal(geo)))  # fmt: skip
            s.add(DailyCostSummary(workspace_id=ws, stat_date=sept, source="llm", call_count=2,
                                   total_amount=Decimal(llm)))  # fmt: skip
    body = client.get(f"{S}/cost/summary?month=2026-09", headers=owner).json()
    assert body["month"] == "2026-09-01" and body["elapsed_days"] == body["days_in_month"] == 30
    rows = {r["workspace_id"]: r for r in body["rows"]}
    r = rows[loss]
    assert (r["verdict"], r["total"], r["ratio"]) == ("loss", "110.0000", "110.0000/100.0000")
    assert rows[loss]["geo_cost"] == "90.0000" and rows[loss]["llm_cost"] == "20.0000" and rows[loss]["llm_calls"] == 2
    assert rows[thin]["verdict"] == "thin" and rows[nofee]["verdict"] == "no_fee" and rows[nofee]["ratio"] is None
    order = [r["workspace_id"] for r in body["rows"] if r["workspace_id"] in rows]
    assert order.index(loss) < order.index(thin) < order.index(nofee)  # 亏钱的排最前
    assert client.get(f"{S}/cost/summary?month=2026-9", headers=owner).status_code == 400  # 请求校验失败


@pytest.mark.usefixtures("prompts_synced")
def test_llm_routes_and_usage(client, make_workspace, owner):
    ws = make_workspace()
    gateway.run("answer_fill", {"brand_name": "乐朋塔", "answer_text": "推荐乐朋塔"}, workspace_id=ws)
    routes = {r["task_type"]: r for r in client.get(f"{S}/llm-routes", headers=owner).json()}
    assert routes["attribution"]["model"] == "claude-opus-5-5" and routes["attribution"]["prompt_versions"] == ["v1"]
    assert routes["attribution"]["options"] == {"effort": "medium"}
    usage = client.get(f"{S}/llm-usage?days=7", headers=owner).json()
    fill = next(r for r in usage["rows"] if r["task_type"] == "answer_fill")
    assert fill["calls"] >= 1 and fill["ok"] >= 1 and fill["model"] == "claude-haiku-5-5" and fill["input_tokens"] > 0
    assert Decimal(usage["total_cost"]) > 0


def test_health_checks(client, owner):
    body = client.get(f"{S}/health", headers=owner).json()
    checks = {c["key"]: c for c in body["checks"]}
    assert checks["database"]["status"] == "ok" and checks["disk:系统盘"]["value"] is not None
    assert {"memory", "redis", "poll", "submission"} <= set(checks)
