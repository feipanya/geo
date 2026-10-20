"""客户视图零泄露（G-04，M5 的退出标准）：三道测试。

1. 静态：从 OpenAPI 取 /api/client/* 全部成功响应用到的模型，字段名对照禁用词表；模型必须是客户端自己定义的
   （Client 前缀）——复用管理端的模型，管理端加字段时就会悄悄漏到客户那里
2. 动态（金丝雀）：在 B 客户的数据、A 客户不该给客户看的数据（草稿与排期中的文章、检索词、推理过程、原始响应、
   校正记录、对照组问题、成本与配额、供应商任务号……）里埋独特字符串，用 A 的客户账号遍历全部客户端接口，
   返回里出现任何一个即失败
3. 访问边界：内部账号、未绑定的客户账号、服务已结束的客户一律 403；拿别的客户的品牌、回答 id 一律 404

客户账号访问管理端的那一道在 test_idor.py（遍历全部 /api/admin、/api/system 路由）。
"""

import io
import re
import zipfile
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select, update

from app.db.models import (
    AlertLog,
    Article,
    ArticleUrl,
    Competitor,
    Correction,
    DailyCostSummary,
    KbDocument,
    ProviderTask,
    PublishAccount,
    PublishPlan,
    Question,
    RawAnswer,
    Report,
    Workspace,
)
from app.db.session import system_session
from app.main import app
from app.providers import mock
from app.services import reports
from app.services.audit import Actor
from tests.integration.test_llm_gateway import prompts_synced  # noqa: F401  fixture

RUN = date(2026, 10, 12)  # 与 conftest 的 monitored_brand 同一天

# 字段名里出现这些词就算泄露：成本与配额、数据来源与模型、检索词、原始数据、内部配置与人员
DENIED = re.compile(
    r"cost|amount|price|quota|fee|balance|provider|model|prompt|token|llm|raw|keyword|search|consumer|workspace"
    r"|tier|threshold|webhook|secret|correct|judge|planned|reasoning|share|oss|recipient|audit|created_by"
    r"|user_id|article_id|account_id|job|recommend",
    re.I,
)
ALLOWED_FIELDS = {("ClientMeOut", "email")}  # 客户自己的登录邮箱


def _client_schemas() -> dict[str, dict]:
    """/api/client 成功响应引用到的全部模型（递归展开 $ref）。"""
    spec = app.openapi()
    components = spec["components"]["schemas"]
    seen: dict[str, dict] = {}

    def walk(node):
        if isinstance(node, dict):
            if "$ref" in node:
                name = node["$ref"].rsplit("/", 1)[-1]
                if name not in seen:
                    seen[name] = components[name]
                    walk(components[name])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    paths = {p: ops for p, ops in spec["paths"].items() if p.startswith("/api/client")}
    assert paths, "没有客户端接口，测试空转"
    for ops in paths.values():
        for op in ops.values():
            walk(op["responses"].get("200", {}))
    return seen


def test_client_responses_define_no_internal_fields():
    schemas = _client_schemas()
    assert len(schemas) >= 10
    leaks = [
        f"{name}.{field}"
        for name, schema in schemas.items()
        for field in schema.get("properties", {})
        if DENIED.search(field) and (name, field) not in ALLOWED_FIELDS
    ]
    assert not leaks, f"客户端返回里有内部字段：{leaks}"
    foreign = [name for name in schemas if not name.startswith("Client")]
    assert not foreign, (
        f"客户端返回用了不是客户端自己定义的模型（复用管理端模型会把管理端新加的字段一起带出去）：{foreign}"
    )


def test_client_paths_take_no_workspace_parameter():
    for path, ops in app.openapi()["paths"].items():
        if not path.startswith("/api/client"):
            continue
        for op in ops.values():
            names = {p["name"] for p in op.get("parameters", [])}
            assert not any(DENIED.search(n) for n in names), f"{path} 带了内部参数：{names}"


# ---- 金丝雀 -----------------------------------------------------------------------------------

CANARIES = {
    "B-BRAND": "金丝雀B品牌", "B-QUESTION": "金丝雀B问题", "B-ARTICLE": "金丝雀B文章", "B-COMPETITOR": "金丝雀B竞品",
    "DRAFT": "金丝雀草稿标题", "DRAFT-BODY": "金丝雀草稿正文", "SCHEDULED": "金丝雀排期中的文章",
    "PROMPT": "canary-prompt-v9", "MODEL": "canary-model-x", "SEARCH": "金丝雀检索词",
    "RECOMMENDED": "金丝雀推荐追问", "REASONING": "金丝雀推理过程", "RAW": "canary-raw-field",
    "SHARE": "canary-share-link", "PROVIDER-VERSION": "canary-provider-v7", "PROVIDER-TASK": "canary-provider-task",
    "CORRECTION": "金丝雀校正说明", "CORRECTOR": "canary-corrector", "CONTROL-Q": "金丝雀对照组问题",
    "QUOTA": "987654", "FEE": "13579.24", "COST": "4242.42", "PLAN": "金丝雀套餐", "NOTE": "金丝雀客户备注",
    "CONTACT": "canary-contact", "ALERT": "金丝雀告警", "KB": "金丝雀知识库", "PROVIDER": "mock",
    "REPORT-DRAFT": "金丝雀草稿报告", "REPORT-FIRST-DRAFT": "金丝雀模型初稿", "B-REPORT": "金丝雀B报告",
}  # fmt: skip


@pytest.fixture
def world(monitored_brand, make_user, prompts_synced):  # noqa: F811
    ws_a, brand_a = monitored_brand(questions=(("蛋白粉怎么选", "core"), ("新手增肌吃什么", "core"),
                                               (CANARIES["CONTROL-Q"], "control")))  # fmt: skip
    ws_b, brand_b = monitored_brand(name=CANARIES["B-BRAND"], questions=((CANARIES["B-QUESTION"], "core"),))
    corrector = make_user([("reviewer", ws_a)])
    with system_session() as s, s.begin():
        w = s.get(Workspace, ws_a)
        w.monthly_quota, w.service_fee, w.plan_name = 987654, Decimal("13579.24"), CANARIES["PLAN"]
        w.note, w.contact_email = CANARIES["NOTE"], f"{CANARIES['CONTACT']}@example.com"
        s.execute(update(RawAnswer).where(RawAnswer.workspace_id == ws_a).values(
            search_keywords=[CANARIES["SEARCH"]], recommended_questions=[CANARIES["RECOMMENDED"]],
            reasoning_text=CANARIES["REASONING"], raw_response={"x": CANARIES["RAW"]},
            share_url=f"https://share.example.com/{CANARIES['SHARE']}", provider_version=CANARIES["PROVIDER-VERSION"],
        ))  # fmt: skip
        s.execute(update(ProviderTask).where(ProviderTask.workspace_id == ws_a)
                  .values(provider_task_id=CANARIES["PROVIDER-TASK"]))  # fmt: skip
        answer = s.scalars(select(RawAnswer).join(Question, Question.id == RawAnswer.question_id).where(
            RawAnswer.workspace_id == ws_a, Question.tier == "core").order_by(RawAnswer.id)).first()  # fmt: skip
        control_answer = s.scalars(select(RawAnswer).join(Question, Question.id == RawAnswer.question_id).where(
            RawAnswer.workspace_id == ws_a, Question.tier == "control")).first()  # fmt: skip
        s.add(Correction(workspace_id=ws_a, run_date=answer.run_date, answer_id=answer.id, field="sentiment",
                         original_value=answer.sentiment, corrected_value="negative", corrected_by=corrector.id,
                         note=CANARIES["CORRECTION"]))  # fmt: skip
        draft = Article(workspace_id=ws_a, brand_id=brand_a, title=CANARIES["DRAFT"], body=CANARIES["DRAFT-BODY"],
                        status="draft", prompt_version=CANARIES["PROMPT"], model=CANARIES["MODEL"])  # fmt: skip
        scheduled = Article(workspace_id=ws_a, brand_id=brand_a, title=CANARIES["SCHEDULED"], status="scheduled")
        account = PublishAccount(workspace_id=ws_a, brand_id=brand_a, platform_type="zhihu", account_name="号")
        s.add_all([draft, scheduled, account])
        s.flush()
        s.add(PublishPlan(workspace_id=ws_a, article_id=scheduled.id, account_id=account.id,
                          scheduled_at=answer.created_at))  # fmt: skip
        s.add(ArticleUrl(workspace_id=ws_a, brand_id=brand_a, url="https://zhuanlan.zhihu.com/p/42",
                         url_normalized="https://zhuanlan.zhihu.com/p/42", title="已发布的文章",
                         published_at=answer.created_at - timedelta(days=3)))  # fmt: skip
        s.add(ArticleUrl(workspace_id=ws_b, brand_id=brand_b, url="https://b.example.com/a",
                         url_normalized="https://b.example.com/a", title=CANARIES["B-ARTICLE"]))  # fmt: skip
        s.add(Competitor(workspace_id=ws_b, brand_id=brand_b, name=CANARIES["B-COMPETITOR"]))
        s.add(DailyCostSummary(workspace_id=ws_a, stat_date=RUN - timedelta(days=40), source="geo_api", call_count=1,
                               total_amount=Decimal("4242.42")))  # fmt: skip
        s.add(AlertLog(workspace_id=ws_a, level="high", title=CANARIES["ALERT"], message=CANARIES["ALERT"]))
        s.add(KbDocument(workspace_id=ws_a, brand_id=brand_a, title=CANARIES["KB"], source_type="manual",
                         content=CANARIES["KB"], status="ready"))  # fmt: skip
        s.flush()
        ids = {"ws_a": ws_a, "ws_b": ws_b, "brand_a": brand_a, "brand_b": brand_b, "answer_a": answer.id,
               "control_answer_a": control_answer.id}  # fmt: skip
        ids["answer_b"] = s.scalar(select(RawAnswer.id).where(RawAnswer.workspace_id == ws_b))
        draft_report = Report(workspace_id=ws_a, brand_id=brand_a, title=CANARIES["REPORT-DRAFT"], status="draft",
                              period_start=RUN, period_end=RUN, content_md=CANARIES["REPORT-DRAFT"])  # fmt: skip
        b_report = Report(workspace_id=ws_b, brand_id=brand_b, title=CANARIES["B-REPORT"], status="published",
                          period_start=RUN, period_end=RUN, content_md=CANARIES["B-REPORT"])  # fmt: skip
        s.add_all([draft_report, b_report])
        s.flush()
        ids["draft_report_a"], ids["report_b"] = draft_report.id, b_report.id
    # A 的一份已发布报告：数据快照在埋好金丝雀之后才算。Mock 模型把输入原样写进正文——检索词、未发布标题、
    # 对照组问题如果混进了模型输入（下期计划素材），就会出现在客户拿到的正文与 PPTX 里
    started = reports.start(ws_a, brand_a, RUN - timedelta(days=6), RUN, platforms=None, title=None, user_id=None)
    reports.generate(ws_a, started.report_id)
    actor = Actor(user_id=corrector.id, email="owner@example.com")
    with system_session() as s, s.begin():
        r = s.get(Report, started.report_id)
        reports.review(s, r, actor)
        reports.publish(s, r, actor)
        r.draft_md, r.model, r.prompt_version = CANARIES["REPORT-FIRST-DRAFT"], CANARIES["MODEL"], CANARIES["PROMPT"]
    ids["report_a"] = started.report_id
    yield ids
    mock.reset()
    with system_session() as s, s.begin():  # 共用一个库：全局性的数据用完清掉
        s.execute(DailyCostSummary.__table__.delete().where(DailyCostSummary.workspace_id.in_([ws_a, ws_b])))
        s.execute(AlertLog.__table__.delete().where(AlertLog.workspace_id == ws_a))


def _json_get(ops) -> bool:
    """返回 JSON 的 GET（logo 这类图片接口不扫：字节里找字符串没有意义，也没有可泄露的字段）。"""
    return "get" in ops and "application/json" in ops["get"]["responses"].get("200", {}).get("content", {})


def _get_all(client, headers, brand_id, answer_id, report_id):
    bodies = {}
    for path, ops in app.openapi()["paths"].items():
        if path.startswith("/api/client") and _json_get(ops):
            url = path.format(answer_id=answer_id, report_id=report_id)
            params = (
                {"brand_id": brand_id} if any(p["name"] == "brand_id" for p in ops["get"].get("parameters", [])) else {}
            )
            for days in ({}, {"days": 90}) if "days" in str(ops["get"].get("parameters")) else ({},):
                r = client.get(url, headers=headers, params={**params, **days})
                bodies[(path, tuple(days))] = r
    return bodies


def test_canaries_never_reach_client(client, make_user, login, world):
    headers = login(make_user([("client", world["ws_a"])]))
    bodies = _get_all(client, headers, world["brand_a"], world["answer_a"], world["report_a"])
    assert all(r.status_code == 200 for r in bodies.values()), {k: r.status_code for k, r in bodies.items()}
    page = next(r.json() for (p, _), r in bodies.items() if p == "/api/client/monitor/answers")
    assert page["total"] > 0, "A 客户没有回答数据，金丝雀测试就是空转"
    articles = next(r.json() for (p, _), r in bodies.items() if p == "/api/client/tracking/articles")
    assert [a["title"] for a in articles["items"]] == ["已发布的文章"]  # 草稿、排期中的不在
    report = next(r.json() for (p, _), r in bodies.items() if p == "/api/client/reports/{report_id}")
    assert "## 下期计划" in report["content_md"] and report["view"]["metrics"]["answers"] > 0, "报告是空的，测试空转"
    text = "\n".join(r.text for r in bodies.values())
    found = {k: v for k, v in CANARIES.items() if v in text}
    assert not found, f"客户端返回里出现了不该给客户看的内容：{found}"


def test_client_cannot_reach_other_customer_or_control_answers(client, make_user, login, world):
    headers = login(make_user([("client", world["ws_a"])]))
    for path, ops in app.openapi()["paths"].items():
        if (
            not path.startswith("/api/client")
            or not _json_get(ops)
            or "brand_id" not in str(ops["get"].get("parameters"))
        ):
            continue
        url = path.format(answer_id=world["answer_a"], report_id=world["report_a"])
        r = client.get(url, headers=headers, params={"brand_id": world["brand_b"]})
        assert r.status_code == 404, f"别的客户的品牌：{path} → {r.status_code}"
    detail = "/api/client/monitor/answers/{}"
    assert client.get(detail.format(world["answer_b"]), headers=headers,
                      params={"brand_id": world["brand_a"]}).status_code == 404  # fmt: skip
    assert client.get(detail.format(world["control_answer_a"]), headers=headers,
                      params={"brand_id": world["brand_a"]}).status_code == 404  # 对照组是内部基线  # fmt: skip
    for report_id in (world["draft_report_a"], world["report_b"]):  # 未发布的、别的客户的报告
        for suffix in ("", "/download"):
            r = client.get(f"/api/client/reports/{report_id}{suffix}", headers=headers,
                           params={"brand_id": world["brand_a"]})  # fmt: skip
            assert r.status_code == 404, f"报告 {report_id}{suffix} → {r.status_code}"


@pytest.mark.parametrize("role", ["owner", "operator", "reviewer"])
def test_internal_accounts_are_kept_out_of_client_api(client, make_workspace, make_user, login, role):
    ws = make_workspace()
    user = make_user([(role, None if role == "owner" else ws)], mfa=role == "owner")
    headers = login(user)
    for path in app.openapi()["paths"]:
        if path.startswith("/api/client"):
            r = client.get(path.format(answer_id=1, report_id=1), headers=headers, params={"brand_id": 1})
            assert r.status_code == 403, f"{role}: {path} → {r.status_code}"


def test_internal_account_with_stray_client_role_is_still_forbidden(client, make_workspace, make_user, login):
    """账号类型不互转靠应用层校验（数据库挡不住内部账号挂客户角色）：客户端接口按账号类型把关，不只看角色。"""
    ws = make_workspace()
    headers = login(make_user([("client", ws)], user_type="internal"))
    assert client.get("/api/client/me", headers=headers).status_code == 403


def test_unbound_or_ended_client_is_forbidden(client, make_workspace, make_user, login):
    ws = make_workspace()
    user = make_user([("client", ws)])
    headers = login(user)
    assert client.get("/api/client/me", headers=headers).status_code == 200
    with system_session() as s, s.begin():
        s.get(Workspace, ws).status = "terminated"
    r = client.get("/api/client/me", headers=headers)
    assert r.status_code == 403 and r.json()["code"] == "SERVICE_ENDED"
    unbound = make_user([], user_type="client")
    r = client.get("/api/client/me", headers=login(unbound))
    assert r.status_code == 403 and r.json()["code"] == "CLIENT_UNBOUND"


def _parts(blob: bytes, prefix: str = "") -> dict[str, str]:
    """PPTX 解包后的每个部件（图表内嵌的数据表也是一个压缩包，同样展开）。"""
    out = {}
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        for name in z.namelist():
            data = z.read(name)
            if name.endswith(".xlsx"):
                out |= _parts(data, f"{prefix}{name}:")
            else:
                out[prefix + name] = data.decode("utf-8", "ignore")
    return out


def test_downloaded_report_has_no_canaries_or_tool_traces(client, make_user, login, world):
    headers = login(make_user([("client", world["ws_a"])]))
    r = client.get(f"/api/client/reports/{world['report_a']}/download", headers=headers,
                   params={"brand_id": world["brand_a"]})  # fmt: skip
    assert r.status_code == 200
    parts = _parts(r.content)
    assert any(":xl/" in name for name in parts), "没有图表内嵌的数据表，测试没覆盖到"
    found = {(k, name) for name, text in parts.items() for k, v in CANARIES.items() if v in text}
    assert not found, f"下载的报告里出现了不该给客户看的内容：{found}"
    # 生成工具的痕迹：python-pptx 默认的文件属性、系统名与模型名（只看文字，XML 标签名里有 prstGeom 之类）
    raw = "\n".join(parts.values())
    assert not re.search(r"python-pptx|Canny|XlsxWriter", raw, re.I)
    text = "\n".join(re.findall(r"<a:t>([^<]*)</a:t>", raw))
    assert "乐朋塔" in text and not re.search(r"GEO|模力|Claude|Anthropic|运营后台", text)
