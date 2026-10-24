"""客户数据删除（H-20，M6 第 3 批，退出标准「删除后活跃库与文件存储零残留」）。

- 在 A 客户的每张租户表里都造数据：表从系统目录枚举（与删除同一套发现方式），有表没造到数据测试自己就失败——
  以后新加的租户表必须在 ROWS 里补一行，不会漏测
- 每个按客户的存储前缀都放文件；A 绑一个客户账号、一个同时属于 B 的内部账号
- 删除后：A 逐表为 0、前缀为空、客户账号匿名停用；B 逐表计数一条不少、文件都在；成本日汇总与审计日志还在
- 扫描本身的反向验证：让删除跳过一张表 / 一个前缀，任务必须失败、列出残留、客户不改成已归档
"""

from datetime import timedelta

import pytest
from sqlalchemy import func, select, text

from app.core.storage import get_storage, workspace_prefixes
from app.core.timeutil import biz_date, month_start, utcnow
from app.db.models import (
    AppUser,
    AsyncJob,
    AuditLog,
    RawAnswer,
    UserSession,
    UserWorkspaceRole,
    Workspace,
    WorkspaceExport,
)
from app.db.session import system_session
from app.services import audit, data_purge
from tests.conftest import uniq

# monitored_brand 已经造了监测相关的表；其余每张租户表一行：(表, 列, 值)。值里的 :名字 是参数
ROWS = [
    ("alert_rule", "workspace_id, rule_type, threshold, channels", ":ws, 'mention_drop', '{}', ARRAY['wecom']"),
    ("alert_log", "workspace_id, level, title", ":ws, 'low', '提醒'"),
    ("answer_keyword_eval", "workspace_id, run_date, answer_id, keyword, nature", ":ws, :rd, :aid, '词', 'positive'"),
    ("answer_video", "workspace_id, run_date, answer_id, title", ":ws, :rd, :aid, '视频'"),
    ("article_review", "workspace_id, article_id, decision", ":ws, :art, 'approved'"),
    ("article_revision", "workspace_id, article_id, revision_no", ":ws, :art, 1"),
    ("article_url", "workspace_id, brand_id, article_id, url, url_normalized", ":ws, :b, :art, :link, :link"),
    ("async_job", "workspace_id, job_type, status", ":ws, 'export', 'succeeded'"),
    ("attribution_analysis", "workspace_id, run_date, question_id", ":ws, :rd, :q"),
    ("brand_guideline", "workspace_id, brand_id, tone", ":ws, :b, '稳'"),
    ("cluster", "workspace_id, brand_id, name", ":ws, :b, '簇'"),
    ("competitor_alias", "workspace_id, competitor_id, alias", ":ws, :comp, '竞别名'"),
    ("correction", "workspace_id, run_date, answer_id, field, corrected_value", ":ws, :rd, :aid, 'sentiment', 'x'"),
    ("cost_record", "workspace_id, run_date, source, amount", ":ws, :rd, 'llm', 1"),
    ("delivery_setting", "workspace_id, display_name", ":ws, '白标'"),
    ("diagnosis", "workspace_id, run_date, question_id, quadrant", ":ws, :rd, :q, 'ideal'"),
    ("direction_analysis", "workspace_id, brand_id", ":ws, :b"),
    ("industry_category", "workspace_id, brand_id, name", ":ws, :b, '品类'"),
    ("invitation", "email, workspace_id, role, token_hash, expires_at", ":email, :ws, 'client', :u, now()"),
    ("kb_chunk", "workspace_id, document_id, chunk_index, content", ":ws, :doc, 0, '片段'"),
    ("keyword", "workspace_id, brand_id, term", ":ws, :b, :u"),
    ("llm_call_log", "run_date, workspace_id, task_type", ":rd, :ws, 'report'"),
    ("owned_domain", "workspace_id, brand_id, domain, platform_type", ":ws, :b, 'zhuanlan.zhihu.com', 'zhihu'"),
    ("product", "workspace_id, brand_id, name", ":ws, :b, '产品'"),
    ("publish_plan", "workspace_id, article_id, account_id, scheduled_at", ":ws, :art, :acct, now()"),
    ("question_candidate", "workspace_id, brand_id, text", ":ws, :b, :u"),
    ("report", "workspace_id, brand_id, title, period_start, period_end, status", ":ws, :b, '报告', :rd, :rd, 'draft'"),
    ("search_keyword_stat", "workspace_id, stat_date, platform_code, keyword", ":ws, :rd, 'doubao', :u"),
    ("source_platform_weight", "workspace_id, stat_month, platform_code, source_domain", ":ws, :rd, 'doubao', :u"),
    ("workspace_export", "workspace_id, status", ":ws, 'expired'"),
]  # fmt: skip


@pytest.fixture
def owner(make_user, login):
    user = make_user([("owner", None)], mfa=True)
    return user, login(user)


def _fill(ws: int, brand: int) -> None:
    with system_session() as s, s.begin():
        aid, rd, qid = s.execute(select(RawAnswer.id, RawAnswer.run_date, RawAnswer.question_id)
                                 .where(RawAnswer.workspace_id == ws).limit(1)).one()  # fmt: skip
        u = uniq("u")
        p = {"ws": ws, "b": brand, "aid": aid, "rd": rd, "q": qid, "u": u, "email": f"{u}@example.com",
             "link": f"https://a.example.com/{u}"}  # fmt: skip

        def returning(table: str, cols: str, vals: str) -> int:
            return s.scalar(text(f"INSERT INTO {table} ({cols}) VALUES ({vals}) RETURNING id"), p)

        p["art"] = returning("article", "workspace_id, brand_id, title", ":ws, :b, '稿'")
        p["comp"] = returning("competitor", "workspace_id, brand_id, name", ":ws, :b, '竞'")
        p["doc"] = returning("kb_document", "workspace_id, brand_id, title, source_type, content",
                             ":ws, :b, '资料', 'manual', '正文'")  # fmt: skip
        p["acct"] = returning("publish_account", "workspace_id, brand_id, platform_type, account_name",
                              ":ws, :b, 'zhihu', '号'")  # fmt: skip
        for table, cols, vals in ROWS:
            s.execute(text(f"INSERT INTO {table} ({cols}) VALUES ({vals}) ON CONFLICT DO NOTHING"), p)
        audit.add(s, audit.Action.CONFIG_CHANGE, audit.CLI_ACTOR, workspace_id=ws, object_type="workspace")
    for prefix in workspace_prefixes(ws):
        get_storage().put(f"{prefix}x/{uniq('f')}.bin", b"x", "application/octet-stream")


def _counts(ws: int) -> dict[str, int]:
    with system_session() as s:
        tables = [t for (t,) in s.execute(data_purge._TABLES)]
        return {t: data_purge._count(s, t, ws) for t in tables}


def _files(ws: int) -> dict[str, int]:
    return {p: sum(1 for _ in get_storage().list_keys(p)) for p in workspace_prefixes(ws)}


def _stages(ws: int) -> list[str]:
    with system_session() as s:
        q = select(AuditLog).where(AuditLog.action == "delete", AuditLog.workspace_id == ws).order_by(AuditLog.id)
        return [a.detail["stage"] for a in s.scalars(q)]


def _world(monitored_brand, make_user, login):
    ws_a, brand_a = monitored_brand()
    ws_b, brand_b = monitored_brand(name="另一家")
    _fill(ws_a, brand_a)
    _fill(ws_b, brand_b)
    client_user = make_user([("client", ws_a)])
    login(client_user)  # 留一个会话
    operator = make_user([("operator", ws_a), ("operator", ws_b)])
    return ws_a, ws_b, client_user, operator


def _delete(client, headers, ws: int, **body) -> dict:
    with system_session() as s:
        name = s.get(Workspace, ws).name
    resp = client.post(f"/api/system/workspaces/{ws}/data-deletion", headers=headers,
                       json={"confirm_name": name, "skip_export": True, **body})  # fmt: skip
    assert resp.status_code == 202, resp.text
    return resp.json()


def _terminate(client, headers, ws: int) -> None:
    resp = client.post(f"/api/system/workspaces/{ws}/status", headers=headers, json={"status": "terminated"})
    assert resp.status_code == 200, resp.text


def test_deletion_leaves_no_residue_and_spares_others(client, owner, monitored_brand, make_user, login):
    _, headers = owner
    ws_a, ws_b, client_user, operator = _world(monitored_brand, make_user, login)
    before_a, before_b, files_b = _counts(ws_a), _counts(ws_b), _files(ws_b)
    empty = sorted(t for t, n in before_a.items() if n == 0)
    assert not empty, f"这些租户表在测试里没造数据，删除没被验证到——在 ROWS 里补一行：{empty}"
    assert all(_files(ws_a).values()) and all(files_b.values())
    with system_session() as s:
        assert s.scalar(select(func.count()).select_from(UserSession).where(UserSession.user_id == client_user.id))

    _terminate(client, headers, ws_a)
    preview = client.get(f"/api/system/workspaces/{ws_a}/data-deletion", headers=headers).json()
    assert preview["can_delete"] and preview["counts"]["raw_answer"] == before_a["raw_answer"]
    assert "audit_log" not in preview["counts"] and "31 天" in preview["backup_note"]

    out = _delete(client, headers, ws_a)
    job = out["last_job"]
    assert job["status"] == "succeeded", job
    assert out["data_deleted_at"] and out["status"] == "archived"
    assert job["result"]["rows"] == sum(n for t, n in before_a.items() if t not in data_purge.KEEP)
    assert job["result"]["files"] == len(workspace_prefixes(ws_a)) and job["result"]["accounts"] == 1

    after_a = _counts(ws_a)
    assert {t: n for t, n in after_a.items() if n and t not in data_purge.KEEP} == {}
    assert after_a["daily_cost_summary"] == before_a["daily_cost_summary"]  # 财务记录保留
    assert after_a["audit_log"] > before_a["audit_log"]  # 审计日志保留，且多了删除的记录
    assert not any(_files(ws_a).values())
    assert _counts(ws_b) == before_b and _files(ws_b) == files_b  # 别的客户一条不少
    assert _stages(ws_a) == ["requested", "done"]

    with system_session() as s:
        w = s.get(Workspace, ws_a)
        assert (w.status, w.contact_name, w.contact_email, w.note) == ("archived", None, None, None)
        assert w.name and w.data_retain_days is not None  # 合同记录留着
        u = s.get(AppUser, client_user.id)
        assert not u.is_active and u.email == f"deleted-{u.id}@deleted.invalid" and u.password_hash is None
        assert not s.scalar(select(func.count()).select_from(UserSession).where(UserSession.user_id == u.id))
        op = s.get(AppUser, operator.id)
        assert op.is_active and op.email == operator.email  # 内部账号不动
        roles = set(s.scalars(select(UserWorkspaceRole.workspace_id).where(UserWorkspaceRole.user_id == op.id)))
        assert roles == {ws_b}
        q = select(AsyncJob).where(AsyncJob.job_type == "workspace_purge").order_by(AsyncJob.id.desc()).limit(1)
        purge = s.scalar(q)
        assert purge.workspace_id is None and purge.params["workspace_id"] == ws_a  # 系统级任务，自己没被删

    # 删除之后：管理端 404、不能再改、不能再导出、不能再删；客户记录在列表里（含删除时间）
    assert client.get(f"/api/admin/workspaces/{ws_a}/brands", headers=headers).status_code == 404
    patch = client.patch(f"/api/system/workspaces/{ws_a}", headers=headers, json={"note": "x"})
    assert patch.status_code == 409 and patch.json()["code"] == "DATA_DELETED"
    exp = client.post(f"/api/system/workspaces/{ws_a}/data-exports", headers=headers, json={})
    assert exp.status_code == 409 and exp.json()["code"] == "DATA_DELETED"
    again = client.post(f"/api/system/workspaces/{ws_a}/data-deletion", headers=headers,
                        json={"confirm_name": "x", "skip_export": True})  # fmt: skip
    assert again.status_code == 409 and again.json()["code"] == "DATA_DELETED"
    listed = client.get("/api/system/workspaces?include_archived=true", headers=headers).json()
    assert any(w["id"] == ws_a and w["data_deleted_at"] for w in listed)


def test_preconditions(client, owner, make_workspace):
    _, headers = owner
    ws = make_workspace()
    url = f"/api/system/workspaces/{ws}/data-deletion"
    with system_session() as s:
        name = s.get(Workspace, ws).name
    r = client.post(url, headers=headers, json={"confirm_name": name, "skip_export": True})
    assert r.status_code == 409 and r.json()["code"] == "NOT_TERMINATED"
    assert [b["code"] for b in client.get(url, headers=headers).json()["blockers"]] == ["NOT_TERMINATED"]
    _terminate(client, headers, ws)
    r = client.post(url, headers=headers, json={"confirm_name": f" {name} ", "skip_export": True})  # 首尾空格不算错
    assert r.status_code == 202 and r.json()["last_job"]["status"] == "succeeded"

    ws2 = make_workspace()
    _terminate(client, headers, ws2)
    url2 = f"/api/system/workspaces/{ws2}/data-deletion"
    with system_session() as s:
        name2 = s.get(Workspace, ws2).name
    r = client.post(url2, headers=headers, json={"confirm_name": "别的名字", "skip_export": True})
    assert r.status_code == 422 and r.json()["code"] == "CONFIRM_MISMATCH"
    r = client.post(url2, headers=headers, json={"confirm_name": name2})
    assert r.status_code == 409 and r.json()["code"] == "EXPORT_REQUIRED"
    with system_session() as s, s.begin():  # 生成过但没下载过的导出包不算；还有后台任务在跑
        s.add(WorkspaceExport(workspace_id=ws2, status="succeeded", download_count=0))
        s.add(AsyncJob(workspace_id=ws2, job_type="export", status="running"))
    r = client.post(url2, headers=headers, json={"confirm_name": name2, "skip_export": True})
    assert r.status_code == 409 and r.json()["code"] == "JOB_RUNNING"
    with system_session() as s, s.begin():
        s.execute(AsyncJob.__table__.update().where(AsyncJob.workspace_id == ws2).values(status="failed"))
    assert client.post(url2, headers=headers, json={"confirm_name": name2}).json()["code"] == "EXPORT_REQUIRED"
    with system_session() as s, s.begin():
        s.execute(WorkspaceExport.__table__.update().where(WorkspaceExport.workspace_id == ws2)
                  .values(download_count=1, last_downloaded_at=utcnow()))  # fmt: skip
    r = client.post(url2, headers=headers, json={"confirm_name": name2})  # 下载过导出包：不用勾选
    assert r.status_code == 202 and r.json()["last_job"]["status"] == "succeeded"

    ws3 = make_workspace()  # 状态接口不能直接改成已归档：只能由删除任务完成
    _terminate(client, headers, ws3)
    r = client.post(f"/api/system/workspaces/{ws3}/status", headers=headers, json={"status": "archived"})
    assert r.status_code == 409


@pytest.mark.parametrize("skip", ["table", "prefix"])
def test_scan_catches_what_deletion_missed(client, owner, monitored_brand, monkeypatch, skip):
    """扫描的反向验证：删除漏了一张表或一个前缀，任务必须失败、列出残留、客户不改成已归档；修好后重跑即可。"""
    _, headers = owner
    ws, brand = monitored_brand()
    _fill(ws, brand)
    _terminate(client, headers, ws)
    real_rows, real_files = data_purge._delete_rows, data_purge._delete_files
    if skip == "table":
        monkeypatch.setattr(data_purge, "_delete_rows",
                            lambda t, w, beat: 0 if t == "answer_reference" else real_rows(t, w, beat))  # fmt: skip
    else:
        monkeypatch.setattr(data_purge, "_delete_files", lambda p: 0 if p.startswith("reports/") else real_files(p))
    out = _delete(client, headers, ws)
    assert out["last_job"]["status"] == "failed"
    assert ("表 answer_reference" if skip == "table" else f"文件 reports/{ws}/") in out["last_job"]["error"]
    assert out["data_deleted_at"] is None and out["status"] == "terminated"
    assert _stages(ws) == ["requested", "failed"]

    monkeypatch.undo()
    out = _delete(client, headers, ws)  # 删除是幂等的：重跑把剩下的删干净
    assert out["last_job"]["status"] == "succeeded" and out["status"] == "archived"
    assert not data_purge.scan(ws)


def test_deletion_order_puts_children_first():
    with system_session() as s:
        order = data_purge.tenant_tables(s)
        edges = [(c, p) for c, p in s.execute(data_purge._EDGES) if c in order and p in order and c != p]
    assert edges, "没有租户表之间的外键，排序测试空转"
    assert all(order.index(c) < order.index(p) for c, p in edges)
    assert not set(order) & set(data_purge.KEEP)


def test_same_ctid_in_another_partition_is_not_touched(make_workspace):
    """分区表的 ctid 只在单个分区内唯一：两个客户在两个空分区里各插一行，ctid 相同；删一个，另一个必须还在。"""
    x, y = make_workspace(), make_workspace()
    m2 = month_start(month_start(biz_date()) + timedelta(days=62))  # 迁移时建好的后两个月、后三个月分区，一般没人写
    m3 = month_start(m2 + timedelta(days=31))
    ids = {"x": x, "y": y}
    insert = text("INSERT INTO answer_video (workspace_id, run_date, answer_id, title) VALUES (:ws, :d, 1, 'v')")
    with system_session() as s, s.begin():
        for ws, day in ((x, m2), (y, m3)):
            s.execute(insert, {"ws": ws, "d": day})
        tids = s.execute(text("SELECT ctid::text FROM answer_video WHERE workspace_id IN (:x, :y)"), ids).all()
    assert len(tids) == 2 and len(set(tids)) == 1, f"两行的 ctid 不同，场景没凑出来：{tids}"
    assert data_purge._delete_rows("answer_video", x, lambda: None) == 1
    with system_session() as s:
        left = s.execute(text("SELECT workspace_id FROM answer_video WHERE workspace_id IN (:x, :y)"), ids)
        assert left.scalars().all() == [y]
