"""切分（《开发执行方案》§4.3）：按 Markdown 标题与段落切，每块约 500 字、同一节内相邻块重叠约 50 字。

- 标题行不进正文，作为标题路径（「一级 › 二级」）挂在块上；检索与生成时以「《文档名》标题路径」给出上下文
- 不跨标题合并、也不跨标题重叠：不同小节的内容拼在一块会让检索命中「半相关」的片段
- 超长段落按句末标点再切；单句仍超长的硬切
- 中文按字计数（与 token 数近似，embedding 的输入上限远高于块长）
"""

import re
from dataclasses import dataclass

TARGET = 500
OVERLAP = 50
MAX = 800
MIN_TAIL = 100
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$")
_SENTENCE = re.compile(r"(?<=[。！？!?；;])")
_CJK = re.compile(r"[㐀-鿿豈-﫿]")


@dataclass(frozen=True)
class Chunk:
    index: int
    heading: str | None
    content: str
    token_count: int


def count_tokens(text: str) -> int:
    cjk = len(_CJK.findall(text))
    return cjk + (len(text) - cjk + 3) // 4


def _sections(text: str) -> list[tuple[str | None, list[str]]]:
    """[(标题路径, [段落…])]"""
    out: list[tuple[str | None, list[str]]] = []
    path: list[tuple[int, str]] = []
    paragraphs: list[str] = []
    buf: list[str] = []

    def flush_para() -> None:
        if buf:
            paragraphs.append("\n".join(buf))
            buf.clear()

    def flush_section() -> None:
        flush_para()
        if paragraphs:
            out.append((" › ".join(t for _, t in path) or None, paragraphs.copy()))
            paragraphs.clear()

    for line in text.split("\n"):
        m = _HEADING.match(line.strip())
        if m:
            flush_section()
            level = len(m.group(1))
            path = [(lv, t) for lv, t in path if lv < level] + [(level, m.group(2))]
        elif line.strip():
            buf.append(line.strip())
        else:
            flush_para()
    flush_section()
    return out


def _pieces(paragraph: str) -> list[str]:
    """把段落切成不超过 MAX 的片段：先按句，单句仍超长的硬切。"""
    if len(paragraph) <= MAX:
        return [paragraph]
    out: list[str] = []
    for sentence in (s for s in _SENTENCE.split(paragraph) if s):
        while len(sentence) > MAX:
            out.append(sentence[:TARGET])
            sentence = sentence[TARGET:]
        out.append(sentence)
    return out


def _tail(text: str) -> str:
    """下一块开头重叠的部分：末尾约 OVERLAP 字，尽量从句子开头起。"""
    tail = text[-OVERLAP:]
    cut = max(tail.find(p) for p in "。！？!?；;\n")
    return tail[cut + 1 :] if 0 <= cut < len(tail) - 10 else tail


def split(text: str) -> list[Chunk]:
    chunks: list[tuple[str | None, str]] = []
    for heading, paragraphs in _sections(text):
        current = ""
        section: list[str] = []
        for para in paragraphs:
            for n, piece in enumerate(_pieces(para)):
                sep = "\n\n" if n == 0 else ""  # 同一段切开的句子直接相连，段与段之间空一行
                if current and len(current) + len(sep) + len(piece) > TARGET:
                    section.append(current)
                    current = _tail(current) + piece
                else:
                    current = f"{current}{sep}{piece}" if current else piece
        if current:
            if section and len(current) < MIN_TAIL and len(section[-1]) + len(current) <= MAX:
                section[-1] = f"{section[-1]}\n\n{current}"
            else:
                section.append(current)
        chunks.extend((heading, c.strip()) for c in section)
    return [Chunk(i, h, c, count_tokens(c)) for i, (h, c) in enumerate(chunks) if c]
