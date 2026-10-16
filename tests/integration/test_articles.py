"""F-05 – F-07：带上下文生成、解析入库与留痕、编辑与修改量、配图上传与读取、四种导出、权限。"""

import io
import zipfile

import pytest
from sqlalchemy import select

from app.db.models import Article, ArticleRevision
from app.db.session import system_session
from app.llm.adapters import mock as mock_llm
from app.services import jobs
from tests.integration.test_llm_gateway import prompts_synced  # noqa: F401  fixture

pytestmark = pytest.mark.usefixtures("prompts_synced")


def _png() -> bytes:
    """真实的 1×1 PNG（Word 导出会真的解析它）。"""
    import struct
    import zlib

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00"))
        + chunk(b"IEND", b"")
    )


PNG = _png()


@pytest.fixture
def ctx(client, make_workspace, make_user, login):
    ws = make_workspace()
    op = login(make_user([("operator", ws)]))
    rv = login(make_user([("reviewer", ws)]))
    cl = login(make_user([("client", ws)]))
    brand = client.post(f"/api/admin/workspaces/{ws}/brands", headers=op, json={"name": "乐朋塔"}).json()["id"]
    base = f"/api/admin/workspaces/{ws}/brands/{brand}"
    client.put(f"{base}/guideline", headers=op, json={"tone": "专业克制", "must_include": ["每份含蛋白质 25 克"],
                                                       "forbidden_words": ["最好"]})  # fmt: skip
    content = "# 乐朋塔\n\n乐朋塔乳清蛋白粉每份含蛋白质 25 克，适合健身入门。"
    doc = {"source_type": "manual", "title": "产品手册", "content": content}
    client.post(f"{base}/kb-documents", headers=op, json=doc)
    return {"ws": ws, "brand": brand, "base": base, "op": op, "rv": rv, "cl": cl}


def _gap_task(client, ctx) -> int:
    r = client.post(f"{ctx['base']}/search-keywords/to-task", headers=ctx["op"], json={"keyword": "新手蛋白粉"})
    if r.status_code == 200 or r.status_code == 201:
        return r.json()["article_id"]
    with system_session() as s, s.begin():  # 没有检测数据时直接造一条缺口任务
        a = Article(workspace_id=ctx["ws"], brand_id=ctx["brand"], title="覆盖检索词「新手蛋白粉」", status="draft",
                    source_type="keyword_gap", target_keywords=["新手蛋白粉"],
                    source_ref={"from": "keyword_gap", "keyword": "新手蛋白粉", "occurrence": 5,
                                "platforms": ["doubao"], "task_key": "keyword_gap:新手蛋白粉"})  # fmt: skip
        s.add(a)
        s.flush()
        return a.id


def _generate(client, ctx, **body):
    r = client.post(f"{ctx['base']}/articles/generate", headers=ctx["op"], json=body)
    assert r.status_code == 202, r.text
    task = client.get(f"/api/admin/tasks/{r.json()['task_id']}", headers=ctx["op"]).json()
    return r.json()["article_id"], task


def test_generate_on_content_task_with_full_context(client, ctx):
    task_id = _gap_task(client, ctx)
    article_id, task = _generate(client, ctx, article_id=task_id, platform="zhihu", word_count=1200)
    assert article_id == task_id and task["status"] == "succeeded" and task["result"]["images"] == 1
    prompt = mock_llm.calls[-1].messages[0]["content"]
    for expected in ("新手蛋白粉", "专业克制", "每份含蛋白质 25 克", "最好", "知乎", "先给结论", "1200",
                     "搜索", "《产品手册》"):  # fmt: skip
        assert expected in prompt, expected  # 目标词、口径、禁用语、平台写法、字数、缺口背景、知识库片段都带上了

    a = client.get(f"{ctx['base']}/articles/{article_id}", headers=ctx["op"]).json()
    assert a["body"] and a["title"].startswith("新手蛋白粉") and len(a["alt_titles"]) == 3
    assert a["images"] == [{"slot": 1, "description": "（模拟）要点对比示意图", "uploaded": False}]
    assert a["prompt_version"] == "v1" and a["model"] == "anthropic/claude-opus-5-5"
    assert a["rag_refs"][0]["title"] == "产品手册" and a["target_platform"] == "zhihu" and a["revisions"] == 1
    assert a["chars"] >= 600 and a["editable"] and a["generating"] is None
    tasks = client.get(f"{ctx['base']}/content-tasks", headers=ctx["op"]).json()
    assert next(t for t in tasks if t["id"] == article_id)["generated"] is True


def test_manual_generate_validation_and_failure_keeps_article(client, ctx):
    r = client.post(f"{ctx['base']}/articles/generate", headers=ctx["op"], json={})
    assert r.status_code == 422 and r.json()["code"] == "NO_TARGET"
    assert (
        client.post(f"{ctx['base']}/articles/generate", headers=ctx["op"], json={"question_id": 999999}).status_code
        == 404
    )
    mock_llm.script("article_gen", ["invalid"])  # 输出不是带标题的 Markdown
    article_id, task = _generate(client, ctx, keywords=["蛋白粉怎么选"])
    assert task["status"] == "failed" and "标题" in task["error"]
    a = client.get(f"{ctx['base']}/articles/{article_id}", headers=ctx["op"]).json()
    assert a["body"] is None and a["title"] == "蛋白粉怎么选"  # 不合格的输出不写进文章
    article_id, task = _generate(client, ctx, article_id=article_id)  # 再生成一次就好了
    assert task["status"] == "succeeded"


def test_edit_revisions_and_change_amount(client, ctx):
    article_id, _ = _generate(client, ctx, keywords=["蛋白粉怎么选"])
    url = f"{ctx['base']}/articles/{article_id}"
    body = client.get(url, headers=ctx["op"]).json()["body"]
    r = client.patch(url, headers=ctx["op"], json={"body": body + "\n\n补充一段真实案例。", "note": "补案例"})
    assert r.status_code == 200 and r.json()["revisions"] == 2
    assert (
        client.patch(url, headers=ctx["op"], json={"body": body + "\n\n补充一段真实案例。"}).json()["revisions"] == 2
    )  # 没变不记
    revs = client.get(f"{url}/revisions", headers=ctx["op"]).json()
    assert [(x["kind"], x["chars_added"], x["chars_removed"]) for x in revs] == [("edit", 9, 0), ("generated", 0, 0)]
    one = client.get(f"{url}/revisions", headers=ctx["op"], params={"revision_id": revs[0]["id"]}).json()[0]
    assert (
        "+补充一段真实案例。" in one["diff"]
        and one["snapshot"].endswith("补充一段真实案例。")
        and one["note"] == "补案例"
    )

    assert client.patch(url, headers=ctx["rv"], json={"title": "审核员改标题"}).status_code == 403
    assert client.get(url, headers=ctx["rv"]).status_code == 200  # 审核员能看
    assert client.get(url, headers=ctx["cl"]).status_code == 403  # 客户看不到未发布的稿子
    with system_session() as s, s.begin():
        s.get(Article, article_id).status = "pending_review"
    assert client.patch(url, headers=ctx["op"], json={"title": "x"}).status_code == 409
    r = client.post(f"{ctx['base']}/articles/generate", headers=ctx["op"], json={"article_id": article_id})
    assert r.status_code == 409 and r.json()["code"] == "NOT_EDITABLE"
    assert client.delete(url, headers=ctx["op"]).status_code == 409


def test_busy_generation_blocks_second_click(client, ctx):
    article_id, _ = _generate(client, ctx, keywords=["蛋白粉怎么选"])
    job = jobs.create("article_generate", workspace_id=ctx["ws"], created_by=None, params={"article_id": article_id})
    r = client.post(f"{ctx['base']}/articles/generate", headers=ctx["op"], json={"article_id": article_id})
    assert r.status_code == 409 and r.json()["code"] == "JOB_RUNNING"
    assert client.get(f"{ctx['base']}/articles/{article_id}", headers=ctx["op"]).json()["generating"] == str(
        job.public_id
    )
    jobs.fail(job.id, "测试结束")


def test_images_and_exports(client, ctx):
    article_id, _ = _generate(client, ctx, keywords=["蛋白粉怎么选"])
    url = f"{ctx['base']}/articles/{article_id}"
    bad = client.post(f"{url}/images/1", headers=ctx["op"], files={"file": ("a.gif", b"GIF89a....", "image/gif")})
    assert bad.status_code == 422 and bad.json()["code"] == "BAD_IMAGE"
    assert (
        client.post(f"{url}/images/2", headers=ctx["op"], files={"file": ("a.png", PNG, "image/png")}).status_code
        == 404
    )
    r = client.post(f"{url}/images/1", headers=ctx["op"], files={"file": ("a.png", PNG, "image/png")})
    assert r.status_code == 200 and r.json()["images"][0]["uploaded"] is True
    img = client.get(f"{url}/images/1", headers=ctx["rv"])
    assert img.status_code == 200 and img.content == PNG and img.headers["content-type"] == "image/png"

    docx = client.get(f"{url}/export", headers=ctx["op"], params={"format": "docx"})
    assert (
        docx.status_code == 200
        and docx.headers["content-disposition"] == f'attachment; filename="geo-article-{article_id}.docx"'
    )
    with zipfile.ZipFile(io.BytesIO(docx.content)) as z:
        assert any(n.startswith("word/media/") for n in z.namelist())  # 已上传的配图嵌进了 Word
    md = client.get(f"{url}/export", headers=ctx["op"], params={"format": "markdown"}).json()["content"]
    assert md.startswith("# ") and "【此处插入配图 1：" in md
    html = client.get(f"{url}/export", headers=ctx["op"], params={"format": "wechat"}).json()["content"]
    assert html.startswith("<section>") and "style=" in html and "<style" not in html
    text = client.get(f"{url}/export", headers=ctx["op"], params={"format": "text"}).json()["content"]
    assert "##" not in text and "**" not in text

    r = client.delete(f"{url}/images/1", headers=ctx["op"])
    assert r.json()["images"][0]["uploaded"] is False
    assert client.get(f"{url}/images/1", headers=ctx["op"]).status_code == 404
    listing = client.get(f"{ctx['base']}/articles", headers=ctx["op"], params={"status": "draft"}).json()
    assert [x["id"] for x in listing] == [article_id] and listing[0]["chars"] > 0
    with system_session() as s:
        assert s.scalar(select(ArticleRevision.kind).where(ArticleRevision.article_id == article_id)) == "generated"
