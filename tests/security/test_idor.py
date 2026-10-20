"""自动化越权测试（A-10）：客户 A 的账号遍历全部端点访问客户 B 的资源，必须全部 404 / 403。

路由是从应用里自动枚举的——新加的端点自动进入测试，不需要有人记得来补。
新端点带了新的路径参数时，测试会失败并提示在 B_RESOURCE_IDS 里补一个 B 客户的真实 id。
"""

import re
import uuid

import pytest

from app.core.timeutil import biz_date, utcnow
from app.db.models import (
    Article,
    ArticleUrl,
    Brand,
    BrandAlias,
    Competitor,
    KbDocument,
    Keyword,
    OwnedDomain,
    PublishAccount,
    PublishPlan,
    Question,
    QuestionCandidate,
    RawAnswer,
    Report,
)
from app.db.session import system_session
from app.main import app
from app.services import jobs


def _routes(predicate):
    """从 OpenAPI 枚举路由（FastAPI 0.143 起 app.routes 里是惰性的 _IncludedRouter，不能直接遍历）。

    枚举结果为空时直接失败——空列表会让下面的断言全部"空转通过"。
    """
    found = [
        (method.upper(), path)
        for path, ops in app.openapi()["paths"].items()
        if predicate(path)
        for method in ops
        if method in {"get", "post", "put", "patch", "delete"}
    ]
    assert found, "路由枚举为空，越权测试没有覆盖任何端点"
    return found


@pytest.fixture
def victim(make_workspace):
    """客户 B 的一整套真实资源：每种路径参数都有一个属于 B 的 id。"""
    ws_b = make_workspace()
    with system_session() as s, s.begin():
        brand = Brand(workspace_id=ws_b, name="B 的品牌")
        s.add(brand)
        s.flush()
        rows = {
            "alias_id": BrandAlias(workspace_id=ws_b, brand_id=brand.id, alias="B 别名"),
            "competitor_id": Competitor(workspace_id=ws_b, brand_id=brand.id, name="B 竞品"),
            "domain_id": OwnedDomain(
                workspace_id=ws_b, brand_id=brand.id, domain="b.example.com", platform_type="other"
            ),
            "question_id": Question(workspace_id=ws_b, brand_id=brand.id, text="B 的问题", tier="core"),
            "candidate_id": QuestionCandidate(workspace_id=ws_b, brand_id=brand.id, text="B 的候选问题"),
            "keyword_id": Keyword(workspace_id=ws_b, brand_id=brand.id, term="B 的核心词"),
            "document_id": KbDocument(
                workspace_id=ws_b,
                brand_id=brand.id,
                title="B 文档",
                source_type="manual",
                content="B 的资料",
                status="ready",
            ),
            "article_url_id": ArticleUrl(
                workspace_id=ws_b,
                brand_id=brand.id,
                url="https://b.example.com/a",
                url_normalized="https://b.example.com/a",
            ),
        }
        s.add_all(rows.values())
        s.flush()
        answer = RawAnswer(
            workspace_id=ws_b,
            run_date=biz_date(),
            brand_id=brand.id,
            question_id=rows["question_id"].id,
            provider="mock",
            platform_code="doubao",
            mode="search",
            raw_response={},
        )
        s.add(answer)
        task = Article(workspace_id=ws_b, brand_id=brand.id, title="B 的内容任务", status="draft",
                       source_type="keyword_gap", source_ref={"task_key": "keyword_gap:b"})  # fmt: skip
        account = PublishAccount(workspace_id=ws_b, brand_id=brand.id, platform_type="zhihu", account_name="B 号")
        s.add_all([task, account])
        s.flush()
        plan = PublishPlan(workspace_id=ws_b, article_id=task.id, account_id=account.id, scheduled_at=utcnow())
        report = Report(workspace_id=ws_b, brand_id=brand.id, title="B 的报告", period_start=biz_date(),
                        period_end=biz_date(), status="published", content_md="## 本期结论\n- B")  # fmt: skip
        s.add_all([plan, report])
        s.flush()
        ids = {"workspace_id": ws_b, "brand_id": brand.id, "answer_id": answer.id, "article_id": task.id,
               "account_id": account.id, "plan_id": plan.id, "report_id": report.id,
               **{k: v.id for k, v in rows.items()}}  # fmt: skip
    ids["slot"] = 1
    ids["task_id"] = jobs.create("export", workspace_id=ws_b, created_by=None).public_id
    return ids


@pytest.mark.parametrize("attacker_role", ["operator", "reviewer"])
def test_workspace_routes_hide_other_workspaces(client, make_workspace, make_user, login, victim, attacker_role):
    ws_a = make_workspace()
    headers = login(make_user([(attacker_role, ws_a)]))
    routes = _routes(lambda p: "{workspace_id}" in p)
    for method, path in routes:
        try:
            url = path.format(**victim)
        except KeyError as exc:
            pytest.fail(f"{path} 有新的路径参数 {exc}，请在 victim 夹具里补一个 B 客户的真实 id")
        resp = client.request(method, url, headers=headers, json={})
        assert resp.status_code == 404, f"{attacker_role}: {method} {path} → {resp.status_code} {resp.text[:200]}"


@pytest.mark.parametrize("attacker_role", ["operator", "reviewer"])
def test_own_workspace_with_foreign_ids_is_404(client, make_workspace, make_user, login, victim, attacker_role):
    """路径里用自己的客户 id、其余 id 换成 B 客户的：RLS 会挡住数据，但端点也必须明确返回 404，
    不能拿空结果冒充 200（否则「资源在别的客户下」与「资源不存在」可被区分出来）。"""
    ws_a = make_workspace()
    headers = login(make_user([(attacker_role, ws_a)]))
    routes = _routes(lambda p: "{workspace_id}" in p and re.search(r"\{(?!workspace_id\})\w+\}", p))
    for method, path in routes:
        url = path.format(**{**victim, "workspace_id": ws_a})
        resp = client.request(method, url, headers=headers, json={})
        if method == "GET":
            assert resp.status_code == 404, f"{attacker_role}: {method} {path} → {resp.status_code} {resp.text[:200]}"
        else:  # 写操作：请求体校验（400）或权限（403）可能先于资源校验，但绝不能成功或暴露存在性（409）
            assert resp.status_code in (400, 403, 404, 422), f"{attacker_role}: {method} {path} → {resp.status_code}"


@pytest.mark.parametrize("target", ["own", "other"])
def test_client_account_is_kept_out_of_admin_and_system(client, make_workspace, make_user, login, victim, target):
    """客户账号只走 /api/client（M5 第 1 批）：管理端与系统管理的每个路由，不论路径里是自己的客户还是别人的，
    一律 403——统一的 403 不泄露资源是否存在。客户角色带「查看监测数据」功能点，单靠功能点挡不住。"""
    ws_a = make_workspace()
    user = make_user([("client", ws_a)])
    headers = login(user)
    values = {**victim, "user_id": user.id, "ws_id": ws_a, "break_date": "2026-10-14", "code": "doubao"}
    if target == "own":
        values["workspace_id"] = ws_a
    for method, path in _routes(lambda p: p.startswith(("/api/admin", "/api/system"))):
        url = re.sub(r"\{(\w+)\}", lambda m: str(values.get(m[1], 1)), path)
        resp = client.request(method, url, headers=headers, json={})
        assert resp.status_code == 403, f"client({target}): {method} {path} → {resp.status_code} {resp.text[:200]}"


def test_task_of_other_workspace_is_hidden(client, make_workspace, make_user, login, victim):
    headers = login(make_user([("operator", make_workspace())]))
    resp = client.get(f"/api/admin/tasks/{victim['task_id']}", headers=headers)
    assert resp.status_code == 404
    assert client.get(f"/api/admin/tasks/{uuid.uuid4()}", headers=headers).status_code == 404


@pytest.mark.parametrize("role", ["operator", "reviewer", "client"])
def test_system_routes_owner_only(client, make_workspace, make_user, login, role):
    ws = make_workspace()
    user = make_user([(role, ws)])
    headers = login(user)
    routes = _routes(lambda p: p.startswith("/api/system"))
    values = {"user_id": user.id, "ws_id": ws, "break_date": "2026-10-14", "code": "doubao"}
    for method, path in routes:
        url = re.sub(r"\{(\w+)\}", lambda m: str(values.get(m[1], 1)), path)  # 其余 id 用 1：权限检查在取数之前
        resp = client.request(method, url, headers=headers, json={})
        assert resp.status_code == 403, f"{role}: {method} {path} → {resp.status_code}"


def test_every_protected_route_requires_login(client):
    public = {
        "/api/auth/login",
        "/api/auth/refresh",
        "/api/auth/invitation/accept",
        "/api/auth/mfa/setup",
        "/api/auth/mfa/verify",
        "/api/health",
    }
    for method, path in _routes(lambda p: p.startswith("/api/") and p not in public):
        url = re.sub(r"\{(\w+)\}", lambda m: str(uuid.uuid4()) if m[1] == "task_id" else "1", path)
        resp = client.request(method, url, json={})
        assert resp.status_code == 401, f"未登录访问 {method} {path} → {resp.status_code}"
