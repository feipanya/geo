"""文章正文（Markdown 子集）的解析与导出，不加依赖。

支持的写法与模型输出约定一致（《Prompt 设计规范》§3.3）：# / ## / ### 标题、段落、- 与 1. 列表、> 引用、
**加粗**、*斜体*、`代码`、[文字](链接)，以及单独一行的配图位「[配图 n：描述]」。

- 解析生成结果：第一行「# 标题」是标题；最后一个单独成行的 --- 之后是备选标题；配图位统一编号
- 导出：纯文本、公众号 HTML（全部内联样式，公众号编辑器会丢掉 <style>）、Word（python-docx，配图已上传的嵌进去）。
  复制用的三种格式里配图位保留为「【此处插入配图 n：描述】」：各平台都要在自己的编辑器里重新上传图片
"""

import html
import io
import re
from dataclasses import dataclass, field

IMAGE_SLOT = re.compile(r"^\s*\[配图\s*(\d*)\s*[：:]\s*(.+?)\]\s*$")
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$")
_ULIST = re.compile(r"^\s*[-*+]\s+(.+)$")
_OLIST = re.compile(r"^\s*\d+[.、)]\s+(.+)$")
_QUOTE = re.compile(r"^\s*>\s?(.*)$")
_RULE = re.compile(r"^\s*(-{3,}|\*{3,}|_{3,})\s*$")
_INLINE_STRIP = [(re.compile(r"\*\*(.+?)\*\*"), r"\1"), (re.compile(r"(?<!\*)\*(?!\*)(.+?)\*"), r"\1"),
                 (re.compile(r"`(.+?)`"), r"\1"), (re.compile(r"\[([^\]]+)\]\([^)]+\)"), r"\1")]  # fmt: skip
MAX_IMAGES = 3


class ParseError(ValueError):
    """模型输出不合格：给任务失败原因看的。"""


@dataclass
class Parsed:
    title: str
    body: str
    alt_titles: list[str] = field(default_factory=list)
    images: list[dict] = field(default_factory=list)  # [{slot, description, oss_key}]


def strip_inline(text: str) -> str:
    for rx, repl in _INLINE_STRIP:
        text = rx.sub(repl, text)
    return text


def parse_generated(text: str) -> Parsed:
    raw = text.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-zA-Z]*\n?|\n?```$", "", raw).strip()
    lines = raw.splitlines()
    start = next((i for i, line in enumerate(lines) if line.strip()), None)
    m = _HEADING.match(lines[start].strip()) if start is not None else None
    if m is None or len(m.group(1)) != 1:
        raise ParseError("输出的第一行不是「# 标题」")
    title = strip_inline(m.group(2)).strip()
    rest = lines[start + 1 :]
    sep = max((i for i, line in enumerate(rest) if _RULE.match(line)), default=None)
    alt: list[str] = []
    if sep is not None and any("备选标题" in line for line in rest[sep + 1 :]):
        for line in rest[sep + 1 :]:
            item = _OLIST.match(line) or _ULIST.match(line)
            if item and (t := strip_inline(item.group(1)).strip()) and t != title and t not in alt:
                alt.append(t[:100])
        rest = rest[:sep]
    body_lines, images = [], []
    for line in rest:
        slot = IMAGE_SLOT.match(line)
        if slot:
            if len(images) < MAX_IMAGES:
                n = len(images) + 1
                images.append({"slot": n, "description": slot.group(2).strip()[:200], "oss_key": None})
                body_lines.append(f"[配图 {n}：{slot.group(2).strip()}]")
            continue
        body_lines.append(line.rstrip())
    body = re.sub(r"\n{3,}", "\n\n", "\n".join(body_lines)).strip()
    return Parsed(title[:200], body, alt[:5], images)


def char_count(body: str) -> int:
    """字数：去掉 Markdown 标记、配图位与空白后的字符数（中文写作习惯的「字数」）。"""
    total = 0
    for line in body.splitlines():
        if IMAGE_SLOT.match(line):
            continue
        line = _HEADING.sub(r"\2", line)
        line = _ULIST.sub(r"\1", line)
        line = _OLIST.sub(r"\1", line)
        line = _QUOTE.sub(r"\1", line)
        total += len(re.sub(r"\s", "", strip_inline(line)))
    return total


# ---- 分块 --------------------------------------------------------------------------


@dataclass
class Block:
    kind: str  # h / p / ul / ol / quote / image / rule
    text: str = ""
    level: int = 0
    items: list[str] = field(default_factory=list)
    slot: int = 0


def blocks(body: str) -> list[Block]:
    out: list[Block] = []
    para: list[str] = []

    def flush() -> None:
        if para:
            out.append(Block("p", "".join(p.strip() for p in para)))
            para.clear()

    for line in body.splitlines():
        if not line.strip():
            flush()
            continue
        if m := IMAGE_SLOT.match(line):
            flush()
            out.append(Block("image", m.group(2).strip(), slot=int(m.group(1) or 0)))
        elif m := _HEADING.match(line.strip()):
            flush()
            out.append(Block("h", m.group(2), level=len(m.group(1))))
        elif _RULE.match(line):
            flush()
            out.append(Block("rule"))
        elif m := _ULIST.match(line):
            flush()
            if out and out[-1].kind == "ul":
                out[-1].items.append(m.group(1))
            else:
                out.append(Block("ul", items=[m.group(1)]))
        elif m := _OLIST.match(line):
            flush()
            if out and out[-1].kind == "ol":
                out[-1].items.append(m.group(1))
            else:
                out.append(Block("ol", items=[m.group(1)]))
        elif m := _QUOTE.match(line):
            flush()
            if out and out[-1].kind == "quote":
                out[-1].text += m.group(1)
            else:
                out.append(Block("quote", m.group(1)))
        else:
            para.append(line)
    flush()
    return out


def placeholder(b: Block) -> str:
    return f"【此处插入配图 {b.slot}：{b.text}】" if b.slot else f"【此处插入配图：{b.text}】"


# ---- 复制用的三种格式 -------------------------------------------------------------------


def to_markdown(title: str, body: str) -> str:
    lines = [f"# {title}", ""]
    for line in body.splitlines():
        m = IMAGE_SLOT.match(line)
        lines.append(placeholder(Block("image", m.group(2).strip(), slot=int(m.group(1) or 0))) if m else line)
    return "\n".join(lines).strip() + "\n"


def to_text(title: str, body: str) -> str:
    out = [title, ""]
    for b in blocks(body):
        if b.kind in ("h", "p", "quote"):
            out += [strip_inline(b.text), ""]
        elif b.kind == "ul":
            out += [f"· {strip_inline(i)}" for i in b.items] + [""]
        elif b.kind == "ol":
            out += [f"{n}. {strip_inline(i)}" for n, i in enumerate(b.items, 1)] + [""]
        elif b.kind == "image":
            out += [placeholder(b), ""]
    return "\n".join(out).strip() + "\n"


_P = "margin:0 0 16px;line-height:1.75;font-size:16px;color:#333;"
_STYLES = {
    1: "margin:24px 0 12px;font-size:22px;font-weight:bold;color:#111;line-height:1.4;",
    2: "margin:24px 0 12px;font-size:18px;font-weight:bold;color:#111;line-height:1.4;",
    3: "margin:20px 0 10px;font-size:16px;font-weight:bold;color:#111;line-height:1.4;",
}


def _inline_html(text: str) -> str:
    text = html.escape(text, quote=False)
    text = re.sub(r"\*\*(.+?)\*\*", r'<strong style="font-weight:bold;">\1</strong>', text)
    text = re.sub(r"(?<!\*)\*(?!\*)(.+?)\*", r"<em>\1</em>", text)
    text = re.sub(r"`(.+?)`", r"\1", text)
    return re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)  # 公众号正文外链不可点，只留文字


def to_wechat_html(title: str, body: str) -> str:
    """粘进公众号编辑器用：只用内联样式；标题由公众号单独填，这里不放。"""
    parts = []
    for b in blocks(body):
        if b.kind == "h":
            parts.append(f'<h{min(b.level + 1, 4)} style="{_STYLES.get(min(b.level, 3), _STYLES[3])}">'
                         f"{_inline_html(b.text)}</h{min(b.level + 1, 4)}>")  # fmt: skip
        elif b.kind == "p":
            parts.append(f'<p style="{_P}">{_inline_html(b.text)}</p>')
        elif b.kind in ("ul", "ol"):
            tag = b.kind
            items = "".join(f'<li style="margin:0 0 8px;line-height:1.75;">{_inline_html(i)}</li>' for i in b.items)
            parts.append(f'<{tag} style="margin:0 0 16px;padding-left:24px;font-size:16px;color:#333;">{items}</{tag}>')
        elif b.kind == "quote":
            parts.append('<blockquote style="margin:0 0 16px;padding:8px 12px;border-left:3px solid #ddd;color:#666;">'
                         f"{_inline_html(b.text)}</blockquote>")  # fmt: skip
        elif b.kind == "image":
            parts.append(f'<p style="{_P}color:#999;text-align:center;">{html.escape(placeholder(b))}</p>')
        elif b.kind == "rule":
            parts.append('<hr style="border:0;border-top:1px solid #eee;margin:24px 0;">')
    return "<section>" + "".join(parts) + "</section>"


# ---- Word（F-07） ------------------------------------------------------------------------

_RUNS = re.compile(r"(\*\*.+?\*\*|(?<!\*)\*(?!\*).+?\*)")


def _add_runs(paragraph, text: str) -> None:
    for piece in _RUNS.split(re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text.replace("`", ""))):
        if not piece:
            continue
        if piece.startswith("**") and piece.endswith("**") and len(piece) > 4:
            paragraph.add_run(piece[2:-2]).bold = True
        elif piece.startswith("*") and piece.endswith("*") and len(piece) > 2:
            paragraph.add_run(piece[1:-1]).italic = True
        else:
            paragraph.add_run(piece)


def to_docx(title: str, body: str, images: dict[int, bytes] | None = None) -> bytes:
    """images：配图位编号 → 图片内容（已上传的）。没上传的配图位写成提示文字。"""
    from docx import Document
    from docx.shared import Cm

    doc = Document()
    doc.add_heading(title, level=0)
    for b in blocks(body):
        if b.kind == "h":
            doc.add_heading(strip_inline(b.text), level=min(b.level, 3))
        elif b.kind == "p":
            _add_runs(doc.add_paragraph(), b.text)
        elif b.kind in ("ul", "ol"):
            style = "List Bullet" if b.kind == "ul" else "List Number"
            for item in b.items:
                _add_runs(doc.add_paragraph(style=style), item)
        elif b.kind == "quote":
            _add_runs(doc.add_paragraph(style="Intense Quote"), b.text)
        elif b.kind == "image":
            data = (images or {}).get(b.slot)
            try:
                if not data:
                    raise ValueError("没上传")
                doc.add_picture(io.BytesIO(data), width=Cm(15))
                doc.add_paragraph().add_run(b.text).italic = True
            except Exception:  # 没上传，或图片损坏（文件头合法但内容坏了）：写提示，不让整篇导出失败
                doc.add_paragraph().add_run(
                    placeholder(b) if not data else f"【配图 {b.slot} 无法读取，请重新上传】"
                ).italic = True
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
