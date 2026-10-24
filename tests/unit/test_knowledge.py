"""F-01 知识库：文本抽取、切分、网页抓取的 SSRF 防线、Mock 向量与 OpenAI 兼容 embedding。"""

import io
import json

import httpx
import pytest

from app.core import safe_fetch
from app.llm.adapters.mock import MockLLM
from app.llm.adapters.openai_compat import OpenAICompatAdapter
from app.llm.base import LLMServerError
from app.services.knowledge import chunking, extract, retrieval


def _pdf(text: str) -> bytes:
    """手写一个最小的单页 PDF（Helvetica，ASCII）。"""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


def test_extract_plain_docx_pdf():
    assert "蛋白粉" in extract.extract_file("说明.md", "# 标题\n\n蛋白粉的用法说明，适合健身人群。".encode())
    assert "蛋白粉" in extract.extract_file("旧.txt", "蛋白粉的用法说明，适合健身人群。".encode("gb18030"))

    from docx import Document

    doc = Document()
    doc.add_heading("产品手册", level=1)
    doc.add_paragraph("乐朋塔每份含蛋白质 25 克，适合健身入门人群。")
    table = doc.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text, table.rows[0].cells[1].text = "规格", "1kg"
    buf = io.BytesIO()
    doc.save(buf)
    text = extract.extract_file("手册.docx", buf.getvalue())
    assert "# 产品手册" in text and "25 克" in text and "规格 | 1kg" in text

    assert "Lebonta protein powder" in extract.extract_file("a.pdf", _pdf("Lebonta protein powder, 25g per serving"))


@pytest.mark.parametrize(("name", "data", "reason"), [
    ("a.doc", b"x", "docx"),
    ("a.exe", b"x", "只支持"),
    ("a.txt", b"\x00\x01binary", "不是文本"),
    ("a.docx", b"not a zip", "损坏"),
    ("a.pdf", b"%PDF-1.4 broken", "PDF"),
])  # fmt: skip
def test_extract_rejects_bad_files(name, data, reason):
    with pytest.raises(extract.ExtractError, match=reason):
        extract.extract_file(name, data)


def test_extract_rejects_empty_and_truncates_long():
    with pytest.raises(extract.ExtractError, match="没有抽出文字"):
        extract.finish("  \n\n ")
    text, truncated = extract.finish("字" * (extract.MAX_CHARS + 10))
    assert truncated and len(text) == extract.MAX_CHARS
    with pytest.raises(extract.ExtractError, match="超过"):
        extract.extract_file("a.txt", b"a" * (extract.MAX_UPLOAD_BYTES + 1))


def test_extract_html_skips_navigation_and_scripts():
    title, text = extract.extract_html(
        "<html><head><title>乐朋塔 &amp; 健身</title><script>var x=1</script></head><body><nav>首页 菜单</nav>"
        "<h2>怎么选</h2><p>先看蛋白含量</p><ul><li>乳清</li><li>植物</li></ul><footer>版权</footer></body></html>"
    )
    assert title == "乐朋塔 & 健身"
    assert (
        "## 怎么选" in text and "- 乳清" in text and "菜单" not in text and "var x" not in text and "版权" not in text
    )


def test_split_keeps_headings_overlaps_within_section_and_caps_size():
    long_para = "每份含蛋白质 25 克，适合健身入门人群。" * 60
    text = (
        f"# 手册\n\n开头一段。\n\n{long_para}\n\n## 适用人群\n\n健身新手。\n\n### 注意\n\n乳糖不耐受者请选择分离乳清。"
    )
    chunks = chunking.split(text)
    assert all(len(c.content) <= chunking.MAX for c in chunks)
    by_heading = {}
    for c in chunks:
        by_heading.setdefault(c.heading, []).append(c)
    assert set(by_heading) == {"手册", "手册 › 适用人群", "手册 › 适用人群 › 注意"}
    first, second = by_heading["手册"][:2]
    assert second.content[:10] in first.content  # 同一节相邻块有重叠
    assert by_heading["手册 › 适用人群"][0].content == "健身新手。"  # 不跨标题合并
    assert all("人群。\n每份" not in c.content for c in chunks)  # 同一段切开的句子直接相连，不插换行
    assert [c.index for c in chunks] == list(range(len(chunks)))


def test_count_tokens_counts_cjk_per_char():
    assert chunking.count_tokens("蛋白粉") == 3
    assert chunking.count_tokens("protein") == 2


# ---- SSRF ------------------------------------------------------------------------


def _page(request):
    if request.url.path == "/redirect-internal":
        return httpx.Response(302, headers={"location": "http://internal.example/admin"})
    if request.url.path == "/pdf":
        return httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF")
    if request.url.path == "/big":
        return httpx.Response(200, headers={"content-type": "text/html"}, content=b"a" * (safe_fetch.MAX_BYTES + 1))
    return httpx.Response(200, headers={"content-type": "text/html"}, content="<p>正文</p>".encode())


def _resolver(host, port):
    return {"internal.example": ["10.1.2.3"], "meta.example": ["169.254.169.254"]}.get(host, ["93.184.216.34"])


@pytest.mark.parametrize(("url", "reason"), [
    ("http://internal.example/", "内网"),
    ("http://meta.example/latest/meta-data", "内网"),
    ("http://127.0.0.1/", "内网"),
    ("http://[::1]/", "内网"),
    ("http://[::ffff:10.0.0.1]/", "内网"),
    ("http://public.example/redirect-internal", "内网"),  # 跳转到内网同样拦下
    ("file:///etc/passwd", "http"),
    ("http://user:pw@public.example/", "账号密码"),
    ("http://public.example:6379/", "默认端口"),
    ("http://public.example/pdf", "只支持网页"),
    ("http://public.example/big", "超过"),
])  # fmt: skip
def test_fetch_blocks_internal_targets_and_bad_content(url, reason):
    with pytest.raises(safe_fetch.FetchError, match=reason):
        safe_fetch.fetch(url, resolver=_resolver, transport=httpx.MockTransport(_page))


def test_fetch_connects_to_checked_ip_with_original_host():
    seen = []

    def handler(request):
        seen.append((request.url.host, request.headers["host"], request.extensions.get("sni_hostname")))
        return _page(request)

    got = safe_fetch.fetch("https://public.example/a", resolver=_resolver, transport=httpx.MockTransport(handler))
    assert got.text == "<p>正文</p>"
    assert seen == [("93.184.216.34", "public.example", "public.example")]  # 连的是校验过的 IP，证书按原域名校验


# ---- 信源短链展开（B-18，M6 加固） ----------------------------------------------------------


def _hops(request):
    """t.cn 的短链：/ok 跳到公网原文，/inner 跳到内网，/meta 跳到元数据地址，/port 跳到非默认端口，/loop 无限跳。"""
    path, method = request.url.path, request.method
    if request.headers["host"] == "t.cn":
        target = {"/ok": "https://zhuanlan.zhihu.com/p/1", "/inner": "http://internal.example/x",
                  "/meta": "http://169.254.169.254/latest/meta-data", "/port": "http://public.example:8080/x",
                  "/cred": "http://user:pw@public.example/x", "/loop": "https://t.cn/loop",
                  "/rel": "/ok"}[path]  # fmt: skip
        return httpx.Response(301, headers={"location": target})
    if request.headers["host"] == "b23.tv" and method == "HEAD":
        return httpx.Response(405)  # 不支持 HEAD：退回 GET
    if request.headers["host"] == "b23.tv":
        return httpx.Response(302, headers={"location": "https://www.bilibili.com/video/BV1"})
    return httpx.Response(200)


def test_resolve_redirects_follows_public_hops_only():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.host, request.headers["host"]))
        return _hops(request)

    transport = httpx.MockTransport(handler)
    assert safe_fetch.resolve_redirects("https://t.cn/ok", resolver=_resolver, transport=transport) == (
        "https://zhuanlan.zhihu.com/p/1")  # fmt: skip
    assert seen[0] == ("HEAD", "93.184.216.34", "t.cn")  # 连的是校验过的 IP，只发 HEAD
    assert safe_fetch.resolve_redirects("https://t.cn/rel", resolver=_resolver, transport=transport) == (
        "https://zhuanlan.zhihu.com/p/1")  # 相对地址的跳转  # fmt: skip
    seen.clear()
    got = safe_fetch.resolve_redirects("https://b23.tv/x", resolver=_resolver, transport=transport)
    assert got == "https://www.bilibili.com/video/BV1" and [m for m, *_ in seen[:2]] == ["HEAD", "GET"]


@pytest.mark.parametrize(("path", "reason"), [
    ("/inner", "内网"), ("/meta", "内网"), ("/port", "默认端口"), ("/cred", "账号密码"), ("/loop", "跳转超过"),
])  # fmt: skip
def test_resolve_redirects_stops_at_bad_hops(path, reason):
    with pytest.raises(safe_fetch.FetchError, match=reason):
        safe_fetch.resolve_redirects(f"https://t.cn{path}", resolver=_resolver, transport=httpx.MockTransport(_hops))


def test_short_link_resolver_keeps_original_when_a_hop_is_internal():
    from app.services.monitoring import polling

    resolve = polling.short_link_resolver(resolver=_resolver, transport=httpx.MockTransport(_hops))
    assert resolve("https://t.cn/ok") == "https://zhuanlan.zhihu.com/p/1"
    assert resolve("https://t.cn/inner") is None  # 不合规：放弃展开，入库时保留原链接
    assert resolve("https://t.cn/meta") is None


# ---- embedding -----------------------------------------------------------------


def test_mock_vectors_are_deterministic_normalized_and_similar_for_similar_text():
    m = MockLLM()
    a, b, c = m.embed("x", ["乐朋塔蛋白粉适合健身入门", "乐朋塔蛋白粉适合健身新手", "今天天气晴朗"], 1024).vectors
    dot = lambda u, v: sum(x * y for x, y in zip(u, v, strict=True))  # noqa: E731
    assert len(a) == 1024 and abs(dot(a, a) - 1) < 1e-9
    assert dot(a, b) > 0.6 > dot(a, c)
    assert m.embed("x", ["乐朋塔蛋白粉适合健身入门"], 1024).vectors[0] == a


def test_openai_compat_embeddings_request_and_order():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        data = [{"index": 1, "embedding": [0.0, 1.0]}, {"index": 0, "embedding": [1.0, 0.0]}]
        return httpx.Response(200, json={"data": data, "usage": {"prompt_tokens": 12, "total_tokens": 12}})

    adapter = OpenAICompatAdapter("https://emb.example.com/v1", "sk-x", 30, transport=httpx.MockTransport(handler))
    resp = adapter.embed("text-embedding-v3", ["甲", "乙"], 2)
    assert resp.vectors == [[1.0, 0.0], [0.0, 1.0]] and resp.input_tokens == 12  # 按 index 还原顺序
    assert seen == [{"model": "text-embedding-v3", "input": ["甲", "乙"], "dimensions": 2, "encoding_format": "float"}]
    bad = OpenAICompatAdapter("https://emb.example.com/v1", "k", 30,
                              transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"x": 1})))  # fmt: skip
    with pytest.raises(LLMServerError):
        bad.embed("m", ["a"], 2)


def test_keyword_terms_weight_target_words_over_bigrams():
    terms = retrieval.terms("蛋白粉怎么选 whey", ["乐朋塔"])
    assert terms["乐朋塔"] == 3.0 and terms["蛋白"] == 1.0 and terms["whey"] == 1.0
