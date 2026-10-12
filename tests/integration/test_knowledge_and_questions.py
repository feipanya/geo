"""B-21 / B-22 / C-03：知识库基础、问题管理、监测配置与成本预估。"""

from decimal import Decimal

import pytest
from sqlalchemy import select

from app.db.models import AuditLog
from app.db.session import system_session


@pytest.fixture
def setup(client, make_workspace, make_user, login):
    ws = make_workspace()
    owner = login(make_user([("owner", None)], mfa=True))
    operator = login(make_user([("operator", ws)]))
    brand = client.post(f"/api/admin/workspaces/{ws}/brands", headers=operator, json={"name": "乐朋塔"}).json()["id"]
    base = f"/api/admin/workspaces/{ws}/brands/{brand}"
    return {"ws": ws, "brand": brand, "base": base, "owner": owner, "operator": operator}


def test_aliases_competitors_domains(client, setup):
    base, h = setup["base"], setup["operator"]
    assert client.post(f"{base}/aliases", headers=h, json={"alias": "Lebonta"}).status_code == 201
    assert client.post(f"{base}/aliases", headers=h, json={"alias": "Lebonta"}).status_code == 409  # 唯一约束
    r = client.post(
        f"{base}/competitors", headers=h,
        json={"name": "竞品甲", "domains": ["https://WWW.Rival.com/x", "rival.com"], "aliases": ["甲", "甲", "Rival"]},
    )  # fmt: skip
    assert r.status_code == 201
    comp = r.json()
    assert comp["domains"] == ["rival.com"] and comp["aliases"] == ["甲", "Rival"]  # 去重 + 规范化
    r = client.patch(f"{base}/competitors/{comp['id']}", headers=h, json={"aliases": ["新别名"]})
    assert r.json()["aliases"] == ["新别名"]
    r = client.post(
        f"{base}/owned-domains", headers=h, json={"domain": "https://zhuanlan.zhihu.com/p/1", "platform_type": "zhihu"}
    )
    assert r.status_code == 201 and r.json()["domain"] == "zhuanlan.zhihu.com"
    bad = client.post(f"{base}/owned-domains", headers=h, json={"domain": "not-a-domain", "platform_type": "zhihu"})
    assert bad.status_code == 422
    assert client.delete(f"{base}/competitors/{comp['id']}", headers=h).status_code == 204
    assert client.get(f"{base}/competitors", headers=h).json() == []


def test_question_crud_import_and_batch_tier(client, setup):
    base, h = setup["base"], setup["operator"]
    q = client.post(f"{base}/questions", headers=h, json={"text": "蛋白粉怎么选", "tier": "core"}).json()
    assert client.post(f"{base}/questions", headers=h, json={"text": "蛋白粉怎么选"}).status_code == 422  # 重复
    csv_text = "﻿text,tier,use_reasoning\n蛋白粉怎么选,core,\n运动后吃什么,important,是\n乳清和植物蛋白哪个好,,\n"
    r = client.post(f"{base}/questions/import", headers=h, json={"csv": csv_text})
    assert r.json() == {"created": 2, "skipped_duplicates": 1}
    bad = client.post(f"{base}/questions/import", headers=h, json={"csv": "text,tier\n好问题啊,vip\n另一个,core\n"})
    assert bad.status_code == 422 and bad.json()["detail"] == [{"line": 2, "reason": "tier 不合法：vip"}]
    page = client.get(f"{base}/questions", headers=h).json()
    assert page["total"] == 3  # 有错误的那一批一行都没进
    ids = [i["id"] for i in page["items"]]
    assert client.post(
        f"{base}/questions/batch-tier", headers=h, json={"question_ids": ids, "tier": "control"}
    ).json() == {"updated": 3}
    assert (
        client.patch(f"{base}/questions/{q['id']}", headers=h, json={"is_active": False}).json()["is_active"] is False
    )
    assert client.delete(f"{base}/questions/{q['id']}", headers=h).status_code == 204
    assert client.get(f"{base}/questions", headers=h).json()["total"] == 2


def _seed_doc_example(client, base, h):
    """《技术方案》§4 方案 A：核心 20 题深度 / 重要 60 / 长尾 150 / 对照 10。"""
    rows = (
        [f"核心问题{i},core,1" for i in range(20)] + [f"重要问题{i},important," for i in range(60)]
        + [f"长尾问题{i},longtail," for i in range(150)] + [f"对照问题{i},control," for i in range(10)]
    )  # fmt: skip
    assert (
        client.post(
            f"{base}/questions/import", headers=h, json={"csv": "text,tier,use_reasoning\n" + "\n".join(rows)}
        ).json()["created"]
        == 240
    )
    three = ["doubao", "yuanbao", "deepseek"]
    twice_weekly = {"frequency_type": "weekly", "frequency_detail": {"weekdays": [1, 4]}}
    twice_monthly = {"frequency_type": "monthly", "frequency_detail": {"days": [1, 15]}}
    return [
        {"tier": "core", "platform_codes": three, "mode": "search", "frequency_type": "daily"},
        {"tier": "important", "platform_codes": three, **twice_weekly},
        {"tier": "longtail", "platform_codes": ["doubao", "deepseek"], **twice_monthly},
        {"tier": "control", "platform_codes": three, "frequency_type": "daily"},
    ]


def test_estimate_matches_tech_plan_example(client, setup):
    base, owner = setup["base"], setup["owner"]
    configs = _seed_doc_example(client, base, owner)
    r = client.post(f"{base}/monitor-configs/estimate-cost", headers=owner, json={"configs": configs})
    body = r.json()
    assert body["monthly_calls"] == 4740
    assert Decimal(body["monthly_cost"]) == Decimal("588.6")  # 324 + 129.6 + 54 + 81，文档写约 589
    core = next(t for t in body["breakdown"] if t["tier"] == "core")
    assert core["calls"] == 1800 and core["reasoning_calls"] == 1800 and Decimal(core["cost"]) == Decimal("324")
    assert "doubao/search" in body["default_price_used"]  # 尚无实测单价，按基础价估


def test_operator_sees_calls_but_not_money(client, setup):
    base, op = setup["base"], setup["operator"]
    configs = _seed_doc_example(client, base, op)
    body = client.post(f"{base}/monitor-configs/estimate-cost", headers=op, json={"configs": configs}).json()
    assert body["monthly_calls"] == 4740
    assert body["monthly_cost"] is None and all(t["cost"] is None for t in body["breakdown"])


def test_monitor_config_upsert_validation_and_audit(client, setup):
    base, op = setup["base"], setup["operator"]
    ok = [
        {
            "tier": "core",
            "platform_codes": ["doubao"],
            "frequency_type": "weekly",
            "frequency_detail": {"weekdays": [4, 1, 1]},
        }
    ]
    r = client.put(f"{base}/monitor-configs", headers=op, json=ok)
    assert r.status_code == 200 and r.json()[0]["frequency_detail"] == {"weekdays": [1, 4]}
    assert (
        client.put(f"{base}/monitor-configs", headers=op, json=[{**ok[0], "platform_codes": ["nope"]}]).status_code
        == 422
    )
    assert (
        client.put(f"{base}/monitor-configs", headers=op, json=[{**ok[0], "frequency_detail": {}}]).status_code == 422
    )
    with system_session() as s:
        actions = s.scalars(select(AuditLog.action).where(AuditLog.workspace_id == setup["ws"])).all()
    assert "config_change" in actions


def test_reviewer_cannot_edit_knowledge_or_config(client, setup, make_user, login):
    rev = login(make_user([("reviewer", setup["ws"])]))
    base = setup["base"]
    assert client.get(f"{base}/questions", headers=rev).status_code == 200
    assert client.post(f"{base}/questions", headers=rev, json={"text": "x问题"}).status_code == 403
    assert client.put(f"{base}/monitor-configs", headers=rev, json=[]).status_code == 403
