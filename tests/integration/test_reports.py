"""复盘报告（G-01 / G-02，M5 第 5 批）：数据快照、起草、两项校验、审阅与发布、PPTX、客户端只见已发布的。"""

import io
import re
import zipfile
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.timeutil import biz_date
from app.db.models import Article, ArticleUrl, AuditLog, RawAnswer, Report
from app.db.session import system_session
from app.llm.adapters import mock as mock_llm
from app.services import delivery, reports
from tests.conftest import MONITOR_RUN
from tests.integration.test_llm_gateway import prompts_synced  # noqa: F401  fixture

pytestmark = pytest.mark.usefixtures("prompts_synced")
START, END = MONITOR_RUN - timedelta(days=6), MONITOR_RUN


@pytest.fixture
def rep(client, monitored_brand, make_user, login):
    ws, brand = monitored_brand()
    with system_session() as s, s.begin():
        s.add(ArticleUrl(workspace_id=ws, brand_id=brand, url="https://zhuanlan.zhihu.com/p/7",
                         url_normalized="https://zhuanlan.zhihu.com/p/7", title="蛋白粉选购指南",
                         platform_type="zhihu", published_at=datetime(2026, 10, 9, 2, tzinfo=UTC)))  # fmt: skip
        s.add(Article(workspace_id=ws, brand_id=brand, title="还没发布的草稿标题", status="draft",
                      source_type="keyword_gap", target_keywords=["未发布目标词"]))  # fmt: skip
        search_words = {k for row in s.scalars(select(RawAnswer.search_keywords).where(RawAnswer.workspace_id == ws))
                        for k in row or ()}  # fmt: skip
    return {
        "ws": ws, "brand": brand, "base": f"/api/admin/workspaces/{ws}/brands/{brand}/reports",
        "op": login(make_user([("operator", ws)])), "rv": login(make_user([("reviewer", ws)])),
        "owner": login(make_user([("owner", None)], mfa=True)), "cl": login(make_user([("client", ws)])),
        "search_words": search_words,
    }  # fmt: skip


def _draft(client, rep, **body) -> int:
    payload = {"period_start": START.isoformat(), "period_end": END.isoformat(), **body}
    r = client.post(rep["base"], headers=rep["op"], json=payload)
    assert r.status_code == 202, r.text
    task = client.get(f"/api/admin/tasks/{r.json()['task_id']}", headers=rep["op"]).json()
    assert task["status"] == "succeeded", task
    return r.json()["report_id"]


def _get(client, rep, report_id: int, who: str = "op") -> dict:
    r = client.get(f"{rep['base']}/{report_id}", headers=rep[who])
    assert r.status_code == 200, r.text
    return r.json()


def test_draft_then_review_publish_and_client_sees_only_published(client, rep):
    rid = _draft(client, rep)
    d = _get(client, rep, rid)
    assert d["status"] == "draft" and d["version"] == 1 and d["origin"] == "manual"
    assert d["content_md"] == d["draft_md"]
    assert [h for h in re.findall(r"^## (.+)$", d["content_md"], re.M)] == list(reports.SECTIONS)
    assert d["model"] and d["prompt_version"] == "v1" and d["data_as_of"]
    assert d["checks"] == {"numbers": [], "traces": []}  # Mock 只用输入里的数字
    view = d["view"]
    assert view["period"] == {"start": START.isoformat(), "end": END.isoformat(), "days": 7}
    assert [p["name"] for p in view["platforms"]] == ["DeepSeek", "豆包"]
    assert view["control"] is not None and view["control"]["answers"] > 0
    assert [a["title"] for a in view["actions"]] == ["蛋白粉选购指南"]
    assert len(view["trend"]) == 7 and view["competitors"][0]["kind"] in ("own", "competitor", "other")

    # 与客户看板同口径：同一窗口的提及率 x/n 一致
    dash = client.get("/api/client/monitor/dashboard", headers=rep["cl"],
                      params={"brand_id": rep["brand"], "days": 7}).json()  # fmt: skip
    rate = view["metrics"]["rates"]["mention_rate"]
    assert (rate["x"], rate["n"]) == (dash["mention_rate"]["x"], dash["mention_rate"]["n"]) and rate["n"] > 0

    # 下期计划素材：检索词与未发布标题不进模型输入（报告会给客户看）
    inputs = "\n".join(v for v in d["llm_inputs"].values() if v)
    assert rep["search_words"] and not any(w in inputs for w in rep["search_words"])
    assert "还没发布的草稿标题" not in inputs and "未发布目标词" not in inputs
    assert d["next_plan"]["open_tasks"]["keyword_gap"] == 1

    # 客户在发布前看不到
    assert client.get("/api/client/reports", headers=rep["cl"], params={"brand_id": rep["brand"]}).json()["items"] == []
    assert client.get(f"/api/client/reports/{rid}", headers=rep["cl"],
                      params={"brand_id": rep["brand"]}).status_code == 404  # fmt: skip

    # 改稿：编造的数字与工具名标出来
    edited = d["content_md"].replace("## 下期计划", "## 下期计划\n- 提及率有望提升到 99.9%，由 GEO 系统自动优化")
    d = client.patch(f"{rep['base']}/{rid}", headers=rep["op"], json={"content_md": edited}).json()
    assert [n["value"] for n in d["checks"]["numbers"]] == ["99.9"]
    assert [t["word"] for t in d["checks"]["traces"]] == ["GEO"]
    assert d["draft_md"] != d["content_md"]

    # 审阅：运营不能标记已审；审核员可以；已审再改退回草稿
    assert client.post(f"{rep['base']}/{rid}/review", headers=rep["op"]).status_code == 403
    assert client.post(f"{rep['base']}/{rid}/review", headers=rep["rv"]).json()["status"] == "reviewed"
    d = client.patch(f"{rep['base']}/{rid}", headers=rep["op"], json={"content_md": d["draft_md"]}).json()
    assert d["status"] == "draft" and d["reviewed_at"] is None and d["checks"]["numbers"] == []
    r = client.post(f"{rep['base']}/{rid}/publish", headers=rep["owner"])
    assert r.status_code == 409 and r.json()["code"] == "NOT_REVIEWED"
    client.post(f"{rep['base']}/{rid}/review", headers=rep["rv"])

    # 发布只给 owner
    for who in ("op", "rv"):
        assert client.post(f"{rep['base']}/{rid}/publish", headers=rep[who]).status_code == 403
    d = client.post(f"{rep['base']}/{rid}/publish", headers=rep["owner"]).json()
    assert d["status"] == "published" and d["published_at"]
    r = client.patch(f"{rep['base']}/{rid}", headers=rep["op"], json={"title": "改个标题"})
    assert r.status_code == 409 and r.json()["code"] == "NOT_EDITABLE"

    # 客户端：列表、详情（终稿与图表数据）、下载存档的 PPTX
    q = {"brand_id": rep["brand"]}
    items = client.get("/api/client/reports", headers=rep["cl"], params=q).json()["items"]
    assert [i["id"] for i in items] == [rid]
    detail = client.get(f"/api/client/reports/{rid}", headers=rep["cl"], params=q).json()
    assert detail["content_md"] == d["content_md"] and detail["view"] == d["view"]
    assert not {"draft_md", "next_plan", "llm_inputs", "checks", "model", "prompt_version"} & set(detail)
    r = client.get(f"/api/client/reports/{rid}/download", headers=rep["cl"], params=q)
    assert r.status_code == 200 and r.headers["content-type"].startswith(reports.PPTX_TYPE)
    assert r.headers["content-disposition"] == f'attachment; filename="report-{END:%Y%m%d}-v1.pptx"'
    admin_copy = client.get(f"{rep['base']}/{rid}/download", headers=rep["op"])
    assert admin_copy.content == r.content  # 已发布的给存档的那一份
    core = zipfile.ZipFile(io.BytesIO(r.content)).read("docProps/core.xml").decode()
    assert f"<dc:creator>{delivery.NEUTRAL_NAME}</dc:creator>" in core
    assert "python-pptx" not in core and "Canny" not in core

    # 撤回：客户立即看不到
    assert client.post(f"{rep['base']}/{rid}/withdraw", headers=rep["op"]).status_code == 403
    assert client.post(f"{rep['base']}/{rid}/withdraw", headers=rep["owner"]).json()["status"] == "reviewed"
    assert client.get("/api/client/reports", headers=rep["cl"], params=q).json()["items"] == []
    assert client.get(f"/api/client/reports/{rid}/download", headers=rep["cl"], params=q).status_code == 404
    with system_session() as s:
        q = select(AuditLog.action).where(AuditLog.object_type == "report", AuditLog.object_id == str(rid),
                                          AuditLog.action.like("report_%"))  # fmt: skip
        actions = list(s.scalars(q.order_by(AuditLog.id)))
    assert actions == ["report_review", "report_review", "report_publish", "report_withdraw"]


def test_regenerate_is_new_version_and_publishing_replaces_the_old_one(client, rep):
    v1 = _draft(client, rep, title="十月第二周复盘")
    client.post(f"{rep['base']}/{v1}/review", headers=rep["rv"])
    client.post(f"{rep['base']}/{v1}/publish", headers=rep["owner"])
    r = client.post(f"{rep['base']}/{v1}/regenerate", headers=rep["op"])
    assert r.status_code == 202
    v2 = r.json()["report_id"]
    d = _get(client, rep, v2)
    assert d["version"] == 2 and d["title"] == "十月第二周复盘" and d["status"] == "draft"
    assert [(v["version"], v["status"]) for v in d["versions"]] == [(1, "published"), (2, "draft")]
    client.post(f"{rep['base']}/{v2}/review", headers=rep["rv"])
    d = client.post(f"{rep['base']}/{v2}/publish", headers=rep["owner"]).json()
    assert [(v["version"], v["status"]) for v in d["versions"]] == [(1, "reviewed"), (2, "published")]
    items = client.get("/api/client/reports", headers=rep["cl"], params={"brand_id": rep["brand"]}).json()["items"]
    assert [i["id"] for i in items] == [v2]  # 客户手里同一周期只有一份
    listed = client.get(rep["base"], headers=rep["rv"]).json()["items"]
    assert [i["version"] for i in listed] == [2, 1]


def test_period_and_platform_validation(client, rep):
    def post(**body):
        return client.post(rep["base"], headers=rep["op"], json=body)

    today = biz_date()
    r = post(period_start=today.isoformat(), period_end=(today + timedelta(days=1)).isoformat())
    assert r.status_code == 422 and r.json()["code"] == "FUTURE_PERIOD"
    r = post(period_start=(END - timedelta(days=92)).isoformat(), period_end=END.isoformat())
    assert r.status_code == 422 and r.json()["code"] == "PERIOD_TOO_LONG"
    r = post(period_start=END.isoformat(), period_end=START.isoformat())
    assert r.status_code == 422 and r.json()["code"] == "BAD_PERIOD"
    r = post(period_start=START.isoformat(), period_end=END.isoformat(), platforms=["nope"])
    assert r.status_code == 422 and r.json()["code"] == "BAD_PLATFORM"
    period = {"period_start": START.isoformat(), "period_end": END.isoformat()}
    assert client.post(rep["base"], headers=rep["rv"], json=period).status_code == 403

    rid = _draft(client, rep, platforms=["deepseek"])
    view = _get(client, rep, rid, "rv")["view"]
    assert [p["code"] for p in view["platforms"]] == ["deepseek"]
    assert [p["code"] for p in view["by_platform"]] == ["deepseek"]


def test_bad_model_output_fails_the_report_and_can_be_redrafted(client, rep):
    mock_llm.script("report", ["invalid"])  # 正文类任务不按 Schema 重试：一次不合格就失败
    r = client.post(rep["base"], headers=rep["op"], json={"period_start": START.isoformat(),
                                                         "period_end": END.isoformat()})  # fmt: skip
    task = client.get(f"/api/admin/tasks/{r.json()['task_id']}", headers=rep["op"]).json()
    assert task["status"] == "failed" and "模型输出不合格" in task["error"]
    d = _get(client, rep, r.json()["report_id"])
    assert d["status"] == "failed" and "模型输出不合格" in d["error"] and d["content_md"] is None
    assert d["view"] is not None  # 快照在调用模型前已经存下
    assert client.post(f"{rep['base']}/{d['id']}/review", headers=rep["rv"]).status_code == 409
    again = client.post(f"{rep['base']}/{d['id']}/regenerate", headers=rep["op"]).json()
    assert _get(client, rep, again["report_id"])["status"] == "draft"


def test_stale_generating_report_shows_as_failed(client, rep):
    rid = _draft(client, rep)
    with system_session() as s, s.begin():  # 模拟 Worker 中途退出：任务已被清理，报告还停在 generating
        s.get(Report, rid).status = "generating"
    d = _get(client, rep, rid)
    assert d["status"] == "failed" and "中断" in d["error"]


def test_overview_step_links_to_reports(client, rep):
    def step():
        page = client.get(f"/api/admin/workspaces/{rep['ws']}/overview", headers=rep["op"]).json()
        return next(st for st in page["steps"] if st["key"] == "report")

    assert step()["status"] == "todo" and step()["route"] == "reports"
    rid = _draft(client, rep)
    assert "1 份待审阅或待发布" in step()["detail"]
    client.post(f"{rep['base']}/{rid}/review", headers=rep["rv"])
    client.post(f"{rep['base']}/{rid}/publish", headers=rep["owner"])
    assert step()["status"] == "done" and "最近一次发布" in step()["detail"]


# ---- 校验规则（纯函数） ----------------------------------------------------------------------


def test_number_check_rules():
    inputs = {
        "metrics": "提及率：本期 41.2%（170/412），变化 -5.0 个百分点；回答 1,234 条",
        "period": "2026-10-06 至 2026-10-12",
    }
    content = "\n".join([
        "## 本期结论",
        "1. 提及率 41.2%（170/412），下降 5 个百分点",  # 列表序号不算；5 与 -5.0 同值
        "2) 共 1234 条回答，周期 10 月 6 日至 10 月 12 日",  # 千分位、日期里的数字都有出处
        "- 预计下期达到 45.3%，增长 3 倍",
    ])  # fmt: skip
    assert [f["value"] for f in reports.check_numbers(content, inputs)] == ["45.3", "3"]
    assert "下期达到" in reports.check_numbers(content, inputs)[0]["context"]


def test_trace_words_skip_monitored_platform_names():
    words = reports.trace_words(["DeepSeek", "ChatGPT"], "anthropic/claude-sonnet-5-5")
    assert "Claude" in words and "claude-sonnet-5-5" in words and "anthropic" in words
    assert "GPT" not in words  # 客户被监测的平台名里有，不算工具痕迹
    flags = reports.check_traces("ChatGPT 与 DeepSeek 上的表现；本报告由 claude 撰写", words)
    assert [f["word"] for f in flags] == ["Claude"]


def test_parse_output_requires_the_four_sections_in_order():
    ok = "前言\n## 本期结论\n- a\n## 本期做了什么\nb\n## 效果与归因\nc\n## 下期计划\n- d"
    assert reports.parse_output(ok).startswith("## 本期结论")
    with pytest.raises(reports.ReportError):
        reports.parse_output("## 本期结论\n## 下期计划\n## 本期做了什么\n## 效果与归因")


def test_default_title():
    assert reports.default_title("乐朋塔", date(2026, 10, 6), date(2026, 10, 12)) == (
        "乐朋塔 复盘报告（2026-10-06 至 2026-10-12）"
    )
