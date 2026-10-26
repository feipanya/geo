"""知识库文档的文本抽取（F-01）：txt / md / docx / pdf 与网页。

只抽纯文本，标题层级转成 Markdown 的 #，切分时用作标题路径。抽不出文字的（扫描版 PDF、空文档）明确报错，
不入库一个空文档。原文件不留存：资料都是网上公开的，原件在客户手里，系统只需要抽出来的文本。
"""

import html
import io
import re
from html.parser import HTMLParser

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_CHARS = 300_000  # 抽取后的字数上限（约 600 个切块），超出截断并在文档上注明
MAX_PDF_PAGES = 300
MIN_CHARS = 20
EXTENSIONS = (".txt", ".md", ".markdown", ".docx", ".pdf")

_ZERO_WIDTH = re.compile(r"[​-‍﻿­]")
_BLANKS = re.compile(r"\n{3,}")
_SPACES = re.compile(r"[ \t　\xa0]+")
_HEADING_STYLE = re.compile(r"(?:heading|标题)\s*(\d)", re.I)


class ExtractError(ValueError):
    """文件抽不出可用的文本：给用户看的原因。"""


def normalize(text: str) -> str:
    text = _ZERO_WIDTH.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    lines = [_SPACES.sub(" ", line).strip() for line in text.split("\n")]
    return _BLANKS.sub("\n\n", "\n".join(lines)).strip()


def finish(text: str) -> tuple[str, bool]:
    """规范化、校验、截断。返回 (文本, 是否被截断)。"""
    text = normalize(text)
    if len(text) < MIN_CHARS:
        raise ExtractError("没有抽出文字（扫描版 PDF、图片需要先转成文字）")
    if len(text) > MAX_CHARS:
        return text[:MAX_CHARS], True
    return text, False


def guess_title(filename: str) -> str:
    stem = filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    return stem.rsplit(".", 1)[0].strip() or "未命名文档"


def extract_file(filename: str, data: bytes) -> str:
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in EXTENSIONS:
        raise ExtractError("只支持 txt、md、docx、pdf（旧版 .doc 请另存为 .docx）")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ExtractError(f"文件超过 {MAX_UPLOAD_BYTES // 1024 // 1024} MB")
    if ext == ".docx":
        return _docx(data)
    if ext == ".pdf":
        return _pdf(data)
    return _plain(data)


def _plain(data: bytes) -> str:
    if b"\x00" in data[:4096]:
        raise ExtractError("不是文本文件")
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ExtractError("无法识别文件编码，请另存为 UTF-8")


def _docx(data: bytes) -> str:
    from docx import Document
    from docx.table import Table

    try:
        doc = Document(io.BytesIO(data))
    except Exception as exc:  # python-docx 对损坏文件抛的异常类型不固定
        raise ExtractError("docx 文件已损坏或不是 Word 文档") from exc
    out: list[str] = []
    for block in doc.iter_inner_content():
        if isinstance(block, Table):
            for row in block.rows:
                cells = [c.text.strip() for c in row.cells]
                if any(cells):
                    out.append(" | ".join(cells))
            out.append("")
            continue
        text = block.text.strip()
        if not text:
            continue
        style = (block.style.name if block.style is not None else "") or ""
        level = _HEADING_STYLE.search(style)
        if style.lower() == "title":
            out.append(f"# {text}")
        elif level:
            out.append("#" * min(int(level.group(1)), 6) + " " + text)
        elif "list" in style.lower() or "列表" in style:
            out.append(f"- {text}")
        else:
            out.append(text)
        out.append("")
    return "\n".join(out)


def _pdf(data: bytes) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise ExtractError("PDF 有打开密码，请先去掉密码")
        pages = reader.pages
        if len(pages) > MAX_PDF_PAGES:
            raise ExtractError(f"PDF 超过 {MAX_PDF_PAGES} 页，请拆分后上传")
        return "\n\n".join((page.extract_text() or "") for page in pages)
    except ExtractError:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError) as exc:
        raise ExtractError("PDF 文件已损坏或无法解析") from exc


# ---- 网页 --------------------------------------------------------------------------

_SKIP = {"script", "style", "noscript", "template", "svg", "nav", "footer", "header", "aside", "form", "iframe"}
_BLOCK = {"p", "div", "section", "article", "br", "tr", "table", "ul", "ol", "blockquote", "pre", "main", "dd", "dt"}
_HEADINGS = {f"h{i}": i for i in range(1, 7)}


class _TextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in _SKIP:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in _HEADINGS:
            self.parts.append("\n\n" + "#" * _HEADINGS[tag] + " ")
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag == "title":
            self._in_title = False
        elif tag in _HEADINGS or tag in _BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        elif not self._skip:
            self.parts.append(data.replace("\n", " "))


def extract_html(markup: str) -> tuple[str, str]:
    """返回 (页面标题, 正文文本)。"""
    parser = _TextParser()
    parser.feed(markup)
    parser.close()
    return html.unescape(parser.title).strip(), "".join(parser.parts)
