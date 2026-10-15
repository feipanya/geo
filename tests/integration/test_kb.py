"""F-01 知识库与品牌口径：三种来源入库、去重、切分与嵌入、向量 / 关键词检索、嵌入失败的降级与补嵌。"""

import io

import httpx
import pytest
from sqlalchemy import func, select

from app.core import safe_fetch
from app.db.models import AuditLog, KbChunk, KbDocument, LlmCallLog
from app.db.session import system_session
from app.llm import gateway
from app.llm.adapters import mock as mock_llm
from app.services.knowledge import documents

MANUAL = {
    "source_type": "manual", "title": "产品手册",
    "content": "# 乐朋塔产品手册\n\n乐朋塔乳清蛋白粉每份含蛋白质 25 克，适合健身入门人群。\n\n"
               "## 怎么吃\n\n训练后 30 分钟内冲服一勺，搭配 300 毫升牛奶。",
}  # fmt: skip


@pytest.fixture
def kb(client, make_workspace, make_user, login):
    mock_llm.reset()
    ws = make_workspace()
    operator = login(make_user([("operator", ws)]))
    reviewer = login(make_user([("reviewer", ws)]))
    brand = client.post(f"/api/admin/workspaces/{ws}/brands", headers=operator, json={"name": "乐朋塔"}).json()["id"]
    yield {"ws": ws, "base": f"/api/admin/workspaces/{ws}/brands/{brand}", "op": operator, "rv": reviewer}
    mock_llm.reset()


def test_guideline_roundtrip_validation_and_permission(client, kb):
    base, op = kb["base"], kb["op"]
    assert client.get(f"{base}/guideline", headers=op).json() == {
        "tone": None, "must_include": [], "forbidden_words": [], "updated_at": None}  # fmt: skip
    body = {"tone": "称呼用「乐朋塔」，语气专业克制", "must_include": [" 蛋白质含量 25 克 ", "蛋白质含量 25 克"],
            "forbidden_words": ["最好", "第一"]}  # fmt: skip
    got = client.put(f"{base}/guideline", headers=op, json=body).json()
    assert got["must_include"] == ["蛋白质含量 25 克"] and got["forbidden_words"] == ["最好", "第一"]  # 去空白、去重
    assert client.get(f"{base}/guideline", headers=kb["rv"]).json()["tone"].startswith("称呼")
    overlap = client.put(f"{base}/guideline", headers=op, json={"must_include": ["第一"], "forbidden_words": ["第一"]})
    assert overlap.status_code == 400
    assert client.put(f"{base}/guideline", headers=kb["rv"], json=body).status_code == 403  # 审核员只能看
    with system_session() as s:
        assert s.scalar(select(func.count()).select_from(AuditLog).where(
            AuditLog.workspace_id == kb["ws"], AuditLog.object_type == "brand_guideline")) == 1  # fmt: skip


def test_manual_document_is_chunked_embedded_and_searchable(client, kb):
    base, op = kb["base"], kb["op"]
    r = client.post(f"{base}/kb-documents", headers=op, json=MANUAL)
    assert r.status_code == 201
    doc = r.json()["document"]
    assert doc["status"] == "ready" and doc["chunk_count"] == 2 and doc["error"] is None
    task = client.get(f"/api/admin/tasks/{r.json()['task_id']}", headers=op).json()
    assert task["status"] == "succeeded" and task["result"]["embedded"] is True

    detail = client.get(f"{base}/kb-documents/{doc['id']}", headers=op).json()
    assert [c["heading"] for c in detail["chunks"]] == ["乐朋塔产品手册", "乐朋塔产品手册 › 怎么吃"]
    assert all(c["embedded"] for c in detail["chunks"])
    listing = client.get(f"{base}/kb-documents", headers=op).json()
    assert listing["search"] == {"mode": "vector", "embedding_model": "mock/text-embedding-v3", "chunks": 2,
                                 "embedded_chunks": 2}  # fmt: skip

    hits = client.get(f"{base}/kb-search", headers=op, params={"q": "训练后怎么冲服"}).json()
    assert hits["mode"] == "vector" and hits["hits"][0]["heading"] == "乐朋塔产品手册 › 怎么吃"
    with system_session() as s:
        logs = s.scalars(select(LlmCallLog).where(LlmCallLog.workspace_id == kb["ws"], LlmCallLog.task_type == "embed"))
        assert {(row.ref_type, row.status) for row in logs} == {("kb_document", "ok"), ("brand", "ok")}

    dup = client.post(f"{base}/kb-documents", headers=op, json={**MANUAL, "title": "换个标题"})
    assert dup.status_code == 409 and dup.json()["detail"]["document_id"] == doc["id"]  # 同一份资料不重复入库


def test_upload_docx_and_reject_unsupported(client, kb):
    from docx import Document

    d = Document()
    d.add_heading("售后政策", level=1)
    d.add_paragraph("乐朋塔支持七天无理由退货，开封后不支持退货。")
    buf = io.BytesIO()
    d.save(buf)
    files = {
        "file": ("售后.docx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    }
    r = client.post(f"{kb['base']}/kb-documents/upload", headers=kb["op"], files=files)
    assert r.status_code == 201
    assert r.json()["document"]["title"] == "售后" and r.json()["document"]["source_type"] == "upload"
    bad = client.post(f"{kb['base']}/kb-documents/upload", headers=kb["op"], files={"file": ("a.doc", b"x", "x")})
    assert bad.status_code == 422 and bad.json()["code"] == "EXTRACT_FAILED"
    assert client.post(f"{kb['base']}/kb-documents/upload", headers=kb["rv"], files=files).status_code == 403


def test_url_document_fetch_title_dedupe_and_blocked(client, kb, monitor_fetch):
    base, op = kb["base"], kb["op"]
    monitor_fetch["https://brand.example/about"] = safe_fetch.Fetched(
        "https://brand.example/about", "text/html",
        "<title>关于乐朋塔</title><h1>关于我们</h1><p>乐朋塔创立于 2018 年，专注运动营养。</p>")  # fmt: skip
    r = client.post(
        f"{base}/kb-documents", headers=op, json={"source_type": "url", "url": "https://brand.example/about"}
    )
    doc = r.json()["document"]
    assert doc["status"] == "ready" and doc["title"] == "关于乐朋塔"  # 没手填标题时用网页标题

    monitor_fetch["https://mirror.example/about"] = monitor_fetch["https://brand.example/about"]
    r = client.post(
        f"{base}/kb-documents", headers=op, json={"source_type": "url", "url": "https://mirror.example/about"}
    )
    assert r.json()["document"]["status"] == "failed" and "《关于乐朋塔》" in r.json()["document"]["error"]

    r = client.post(f"{base}/kb-documents", headers=op, json={"source_type": "url", "url": "http://10.0.0.8/secret"})
    assert r.json()["document"]["status"] == "failed" and "内网" in r.json()["document"]["error"]
    task = client.get(f"/api/admin/tasks/{r.json()['task_id']}", headers=op).json()
    assert task["status"] == "failed"
    assert (
        client.post(f"{base}/kb-documents", headers=op, json={"source_type": "url", "url": "ftp://x"}).status_code
        == 422
    )


@pytest.fixture
def monitor_fetch(monkeypatch):
    """替身网页：登记过的网址返回固定内容，其余照常走真实的地址校验（传输层是返回 404 的替身，不发网络请求）。"""
    pages: dict[str, safe_fetch.Fetched] = {}
    real = safe_fetch.fetch
    offline = httpx.MockTransport(lambda request: httpx.Response(404))

    def fake(url, **_):
        if url in pages:
            return pages[url]
        return real(url, resolver=lambda host, port: [host] if host[0].isdigit() else ["93.184.216.34"],
                    transport=offline)  # fmt: skip

    monkeypatch.setattr(documents.safe_fetch, "fetch", fake)
    return pages


def test_embed_failure_degrades_to_keyword_then_reembed_fills(client, kb):
    base, op = kb["base"], kb["op"]
    mock_llm.script("embed", ["server_error", "server_error"])  # 重试一次仍失败
    doc = client.post(f"{base}/kb-documents", headers=op, json=MANUAL).json()["document"]
    assert doc["status"] == "ready" and doc["error"].startswith("向量化失败")
    hits = client.get(f"{base}/kb-search", headers=op, params={"q": "蛋白粉", "keywords": "乐朋塔"}).json()
    assert hits["mode"] == "keyword" and "没有向量" in hits["note"] and hits["hits"][0]["score"] > 0

    out = documents.reembed()
    assert out.documents >= 1 and out.failed == 0
    listing = client.get(f"{base}/kb-documents", headers=op).json()
    assert listing["search"]["mode"] == "vector" and listing["items"][0]["error"] is None


def test_keyword_mode_when_embedding_not_configured(client, kb, monkeypatch):
    monkeypatch.setattr(gateway, "embedding_model_id", lambda: None)
    base, op = kb["base"], kb["op"]
    r = client.post(f"{base}/kb-documents", headers=op, json=MANUAL).json()
    assert r["document"]["status"] == "ready"
    with system_session() as s:
        assert s.scalar(select(func.count()).select_from(KbChunk).where(KbChunk.embedding_model.is_not(None),
                        KbChunk.document_id == r["document"]["id"])) == 0  # fmt: skip
    hits = client.get(f"{base}/kb-search", headers=op, params={"q": "训练后怎么吃"}).json()
    assert hits["mode"] == "keyword" and hits["note"] == "未配置向量检索，按关键词检索"
    assert hits["hits"][0]["heading"].endswith("怎么吃")


def test_reprocess_busy_and_delete(client, kb):
    base, op = kb["base"], kb["op"]
    doc = client.post(f"{base}/kb-documents", headers=op, json=MANUAL).json()["document"]
    with system_session() as s, s.begin():
        s.get(KbDocument, doc["id"]).status = "processing"
    assert client.post(f"{base}/kb-documents/{doc['id']}/reprocess", headers=op).status_code == 409
    with system_session() as s, s.begin():
        s.get(KbDocument, doc["id"]).status = "ready"
    r = client.post(f"{base}/kb-documents/{doc['id']}/reprocess", headers=op)
    assert r.status_code == 202
    assert client.get(f"/api/admin/tasks/{r.json()['task_id']}", headers=op).json()["status"] == "succeeded"
    assert client.delete(f"{base}/kb-documents/{doc['id']}", headers=op).status_code == 204
    assert client.get(f"{base}/kb-documents/{doc['id']}", headers=op).status_code == 404
    with system_session() as s:
        assert s.scalar(select(func.count()).select_from(KbChunk).where(KbChunk.document_id == doc["id"])) == 0
        assert s.scalar(select(AuditLog.action).where(AuditLog.object_type == "kb_document",
                                                       AuditLog.object_id == str(doc["id"]))) == "delete"  # fmt: skip
    empty = client.get(f"{base}/kb-search", headers=op, params={"q": "蛋白粉"}).json()
    assert empty == {"mode": "empty", "note": "知识库里还没有可用的文档", "hits": []}
