"""H-13 – H-15：prompt 在线编辑出新版本、对比、启用 / 分流 / 回滚，版本绑定模型做 A/B；H-14 路由可改；单价补模型。"""

import uuid

import pytest
from sqlalchemy import select

from app.db.models import AuditLog
from app.db.session import system_session
from tests.integration.test_llm_gateway import prompts_synced  # noqa: F401  fixture

pytestmark = pytest.mark.usefixtures("prompts_synced")
P = "/api/system/prompts"


@pytest.fixture
def owner(make_user, login):
    return login(make_user([("owner", None)], mfa=True))


def _versions(client, owner, task="article_gen"):
    return {v["version"]: v for v in client.get(P, headers=owner, params={"task_type": task}).json()}


def _price(client, owner, model: str):
    body = {"provider": "deepseek", "model": model, "input": "2", "output": "8", "currency": "CNY"}
    r = client.put("/api/system/llm-prices", headers=owner, json=body)
    assert r.status_code == 200 and any(p["key"] == f"deepseek/{model}" for p in r.json()), r.text


def test_new_version_compare_ab_binding_and_rollback(client, ctx, owner):
    assert client.get(P, headers=ctx["op"]).status_code == 403  # 只有 owner
    v1 = _versions(client, owner)["v1"]
    assert v1["is_active"] and v1["ab_weight"] == 100 and v1["model"] is None
    content = client.get(f"{P}/{v1['id']}", headers=owner).json()["content"]
    edited = content.replace("# 角色\n", "# 角色（v2 实验：先给结论）\n", 1)
    model = f"chat-{uuid.uuid4().hex[:6]}"
    body = {
        "task_type": "article_gen",
        "content": edited,
        "note": "开头先给结论",
        "provider": "deepseek",
        "model": model,
    }

    r = client.post(P, headers=owner, json=body)
    assert r.status_code == 422 and r.json()["code"] == "MODEL_UNPRICED"  # 没价的模型记不了账
    _price(client, owner, model)
    for bad in (edited.replace("task: article_gen", "task: expand"), edited + "\n{{undeclared}}\n"):
        r = client.post(P, headers=owner, json={**body, "content": bad})
        assert r.status_code == 422 and r.json()["code"] == "BAD_PROMPT"
    r = client.post(P, headers=owner, json=body)
    v2 = r.json()
    assert r.status_code == 201 and v2["version"] == "v2" and not v2["is_active"]  # 版本号由服务端顺延，新版本不启用
    assert "version: v2" in v2["content"] and v2["model"] == model and v2["note"] == "开头先给结论"

    diff = client.get(f"{P}/compare", headers=owner, params={"a": v1["id"], "b": v2["id"]}).json()["diff"]
    assert "-version: v1" in diff and "+version: v2" in diff and "+# 角色（v2 实验：先给结论）" in diff

    r = client.post(f"{P}/{v2['id']}/activate", headers=owner, json={"exclusive": True})
    assert {v["version"]: (v["is_active"], v["ab_weight"]) for v in r.json()} == {"v2": (True, 100), "v1": (False, 100)}
    gen = client.post(f"{ctx['base']}/articles/generate", headers=ctx["op"], json={"keywords": ["蛋白粉怎么选"]})
    a = client.get(f"{ctx['base']}/articles/{gen.json()['article_id']}", headers=ctx["op"]).json()
    assert a["prompt_version"] == "v2" and a["model"] == f"deepseek/{model}"  # 版本绑定的模型作主模型（H-15）

    r = client.post(f"{P}/{v2['id']}/deactivate", headers=owner)
    assert r.status_code == 409 and r.json()["code"] == "LAST_ACTIVE"  # 至少保留一个启用版本
    r = client.post(f"{P}/{v1['id']}/activate", headers=owner, json={"ab_weight": 30})
    assert {v["version"]: (v["is_active"], v["ab_weight"]) for v in r.json()} == {"v2": (True, 100), "v1": (True, 30)}
    r = client.post(f"{P}/{v1['id']}/activate", headers=owner, json={"exclusive": True})  # 回滚
    assert {v["version"]: v["is_active"] for v in r.json()} == {"v2": False, "v1": True}

    after = _versions(client, owner)
    assert after["v2"]["calls"] >= 1 and after["v2"]["failed"] == 0 and after["v2"]["avg_cost"] is not None
    assert after["v2"]["reference_only"] is True and after["v2"]["reject_rate"] is None  # 还没有审核记录
    with system_session() as s:
        logged = s.scalars(
            select(AuditLog.object_id).where(
                AuditLog.object_type == "prompt_template", AuditLog.object_id.in_([str(v1["id"]), str(v2["id"])])
            )
        ).all()
    assert len(logged) == 4  # 新建、启用 v2、v1 加入分流、回滚都留痕（停用被拒的那次不算）


@pytest.fixture
def route_restored(client, owner):
    before = next(r for r in client.get("/api/system/llm-routes", headers=owner).json() if r["task_type"] == "expand")
    yield before
    body = {k: before[k] for k in ("provider", "model", "fallback_provider", "fallback_model", "max_tokens")}
    assert (
        client.put(
            "/api/system/llm-routes/expand", headers=owner, json={**body, "options": before["options"]}
        ).status_code
        == 200
    )


def test_route_update_validates_models_and_options(client, owner, route_restored):
    url = "/api/system/llm-routes/expand"
    model = f"chat-{uuid.uuid4().hex[:6]}"
    body = {"provider": "deepseek", "model": model, "fallback_provider": "anthropic",
            "fallback_model": "claude-haiku-5-5", "max_tokens": 6000, "options": {"effort": "low"}}  # fmt: skip
    assert client.put(url, headers=owner, json=body).json()["code"] == "MODEL_UNPRICED"
    _price(client, owner, model)
    assert client.put(url, headers=owner, json={**body, "fallback_model": None}).status_code == 422  # 备用模型要成对
    assert client.put(url, headers=owner, json={**body, "options": {"effrt": "low"}}).status_code == 400  # 不认识的参数
    assert client.put("/api/system/llm-routes/nope", headers=owner, json=body).status_code == 404
    r = client.put(url, headers=owner, json={**body, "temperature": "0.3"})
    row = next(x for x in r.json() if x["task_type"] == "expand")
    assert (row["provider"], row["model"], row["max_tokens"], row["temperature"], row["options"]) == (
        "deepseek", model, 6000, 0.3, {"effort": "low"},
    )  # fmt: skip
    with system_session() as s:
        assert s.scalar(
            select(AuditLog.id).where(AuditLog.object_type == "llm_route_config", AuditLog.object_id == "expand")
        )


def test_export_prompts_writes_new_versions_without_overwriting(tmp_path):
    from app.cli import main
    from app.services import audit, llm_admin

    v1 = next(r.template for r in llm_admin.list_versions("classify") if r.template.version == "v1")
    created = llm_admin.create_version("classify", v1.content.replace("# 任务", "# 任务（导出测试）", 1), "导出测试",
                                       audit.CLI_ACTOR)  # fmt: skip
    (tmp_path / "v1").mkdir()
    (tmp_path / "v1" / "classify.md").write_text("已有文件不覆盖", encoding="utf-8")
    assert main(["export-prompts", "--out", str(tmp_path), "--task", "classify"]) == 0
    assert (tmp_path / "v1" / "classify.md").read_text(encoding="utf-8") == "已有文件不覆盖"
    exported = (tmp_path / created.version / "classify.md").read_text(encoding="utf-8")
    assert exported.rstrip("\n") == created.content.rstrip("\n") and "# 任务（导出测试）" in exported
    assert llm_admin.export_prompts(tmp_path, task_type="classify") == []  # 再跑一次什么都不写
