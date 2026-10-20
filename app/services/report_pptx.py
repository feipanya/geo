"""复盘报告 PPTX（G-01，《开发执行方案》§6 M5 口径 1）：python-pptx，16:9，原生图表与表格，客户拿到后可以改。

只读快照与终稿，不查库（logo 由调用方读好传进来）。白标：页脚与文件属性用交付品牌，不出现系统名与工具名——
python-pptx 的默认模板在文件属性里写着「generated using python-pptx」和它作者的名字，这里全部显式覆盖。
"""

import io
import re
from datetime import UTC, datetime
from typing import Any

from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
from pptx.enum.text import PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt

FONT = "Microsoft YaHei"
INK = RGBColor(0x1F, 0x29, 0x33)
MUTED = RGBColor(0x6B, 0x72, 0x80)
ACCENT = RGBColor(0x25, 0x63, 0xEB)
LINE = RGBColor(0xD1, 0xD5, 0xDB)
SOFT = RGBColor(0xF3, 0xF4, 0xF6)
WIDTH, HEIGHT = Inches(13.333), Inches(7.5)
MARGIN = Inches(0.6)
LINES_PER_SLIDE = 13
CHARS_PER_LINE = 44
ROWS_PER_TABLE = 10
CONFIDENCE = {"high": "高", "medium": "中", "low": "低（仅供参考）"}


def render(
    *, title: str, brand_name: str, delivery_name: str, logo: bytes | None, snapshot: dict[str, Any],
    content_md: str, as_of: str | None,
) -> bytes:  # fmt: skip
    deck = _Deck(delivery_name, f"{snapshot['period']['start']} 至 {snapshot['period']['end']}")
    deck.cover(title, brand_name, as_of, _png(logo) if logo else None)
    deck.metrics(snapshot)
    deck.trend(snapshot)
    deck.platforms(snapshot)
    deck.competitors(snapshot)
    deck.actions(snapshot)
    deck.effects(snapshot)
    for heading, blocks in sections(content_md):
        deck.text(heading, blocks)
    return deck.save(title)


def _png(data: bytes) -> bytes:
    """统一转成 png：python-pptx 不收 webp；重新编码也顺手去掉图片里的元数据。"""
    with Image.open(io.BytesIO(data)) as im:
        out = io.BytesIO()
        im.convert("RGBA").save(out, format="PNG")
        return out.getvalue()


# ---- 正文：只认安全的 Markdown 子集（二 / 三级标题、段落、列表、加粗） ---------------------------------

_LIST = re.compile(r"^\s*(?:[-*+]|\d+[.、)])\s+")


def sections(md: str) -> list[tuple[str, list[tuple[str, str]]]]:
    """[(二级标题, [(kind, text)])]，kind：p 段落 / li 列表项 / h 小标题。二级标题之前的内容归到「正文」。"""
    out: list[tuple[str, list[tuple[str, str]]]] = []
    current: list[tuple[str, str]] = []
    heading = "正文"
    for raw in md.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("## "):
            if current:
                out.append((heading, current))
            heading, current = line[3:].strip(), []
        elif line.startswith("#"):
            current.append(("h", line.lstrip("#").strip()))
        elif _LIST.match(line):
            current.append(("li", _LIST.sub("", line)))
        else:
            current.append(("p", line))
    if current:
        out.append((heading, current))
    return out


def _lines(text: str) -> int:
    return max(1, -(-len(text) // CHARS_PER_LINE))


# ---- 版式 ------------------------------------------------------------------------------------


def _font(run, size: int, *, bold: bool = False, color: RGBColor = INK) -> None:
    run.font.size, run.font.bold, run.font.name = Pt(size), bold, FONT
    run.font.color.rgb = color
    rpr = run._r.get_or_add_rPr()
    ea = rpr.find(qn("a:ea"))
    if ea is None:
        ea = rpr.makeelement(qn("a:ea"), {})
        rpr.find(qn("a:latin")).addnext(ea)
    ea.set("typeface", FONT)  # 中文字形单独设，否则落到主题字体


def _run(paragraph, text: str, size: int, *, bold: bool = False, color: RGBColor = INK) -> None:
    run = paragraph.add_run()
    run.text = text
    _font(run, size, bold=bold, color=color)


def _rich(paragraph, text: str, size: int) -> None:
    """**加粗** 拆成单独的 run；其余星号原样保留。"""
    for i, part in enumerate(re.split(r"\*\*(.+?)\*\*", text)):
        if part:
            _run(paragraph, part, size, bold=i % 2 == 1)


class _Deck:
    def __init__(self, delivery_name: str, period: str) -> None:
        self.prs = Presentation()
        self.prs.slide_width, self.prs.slide_height = WIDTH, HEIGHT
        self.blank = self.prs.slide_layouts[6]
        self.delivery_name, self.period = delivery_name, period

    def save(self, title: str) -> bytes:
        cp = self.prs.core_properties
        now = datetime.now(UTC).replace(tzinfo=None)
        cp.title, cp.author, cp.last_modified_by = title, self.delivery_name, self.delivery_name
        cp.subject = cp.keywords = cp.category = cp.comments = cp.content_status = cp.identifier = ""
        cp.language, cp.version, cp.revision = "zh-CN", "", 1
        cp.created = cp.modified = cp.last_printed = now
        out = io.BytesIO()
        self.prs.save(out)
        return out.getvalue()

    def _box(self, slide, left, top, width, height, text: str, size: int, *, bold: bool = False,
             color: RGBColor = INK, align=PP_ALIGN.LEFT):  # fmt: skip
        tf = slide.shapes.add_textbox(left, top, width, height).text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        p.alignment = align
        _run(p, text, size, bold=bold, color=color)
        return tf

    def _slide(self, heading: str):
        slide = self.prs.slides.add_slide(self.blank)
        self._box(slide, MARGIN, Inches(0.4), WIDTH - 2 * MARGIN, Inches(0.7), heading, 26, bold=True)
        bar = slide.shapes.add_shape(1, MARGIN, Inches(1.1), Inches(0.8), Emu(38100))
        bar.fill.solid()
        bar.fill.fore_color.rgb = ACCENT
        bar.line.fill.background()
        page = len(self.prs.slides)
        self._box(slide, MARGIN, HEIGHT - Inches(0.5), Inches(9), Inches(0.3),
                  f"{self.delivery_name} · {self.period}", 10, color=MUTED)  # fmt: skip
        self._box(slide, WIDTH - MARGIN - Inches(1), HEIGHT - Inches(0.5), Inches(1), Inches(0.3), str(page), 10,
                  color=MUTED, align=PP_ALIGN.RIGHT)  # fmt: skip
        return slide

    def cover(self, title: str, brand_name: str, as_of: str | None, logo: bytes | None) -> None:
        slide = self.prs.slides.add_slide(self.blank)
        if logo:
            pic = slide.shapes.add_picture(io.BytesIO(logo), MARGIN, Inches(0.6), height=Inches(0.8))
            if pic.width > Inches(3):  # 很宽的 logo 按宽度收
                pic.height = int(pic.height * Inches(3) / pic.width)
                pic.width = Inches(3)
        self._box(slide, MARGIN, Inches(2.4), WIDTH - 2 * MARGIN, Inches(1.4), title, 36, bold=True)
        self._box(slide, MARGIN, Inches(3.9), WIDTH - 2 * MARGIN, Inches(0.5), f"{brand_name} · {self.period}", 18,
                  color=MUTED)  # fmt: skip
        if as_of:
            self._box(slide, MARGIN, Inches(4.4), WIDTH - 2 * MARGIN, Inches(0.4),
                      f"数据截取时间 {as_of}（北京时间）；之后的人工校正不影响本报告", 12, color=MUTED)  # fmt: skip
        self._box(slide, MARGIN, HEIGHT - Inches(1), WIDTH - 2 * MARGIN, Inches(0.4), self.delivery_name, 14,
                  bold=True, color=ACCENT)  # fmt: skip

    def metrics(self, snap: dict[str, Any]) -> None:
        m = snap["metrics"]
        slide = self._slide("核心指标")
        tiles = [(m["rates"][k], None) for k in ("mention_rate", "top3_rate", "negative_rate")]
        tiles.append((None, m["avg_rank"]))
        width = (WIDTH - 2 * MARGIN - Inches(0.3) * 3) / 4
        for i, (rate, rank) in enumerate(tiles):
            left, top = MARGIN + i * (width + Inches(0.3)), Inches(1.5)
            box = slide.shapes.add_shape(1, left, top, width, Inches(2.4))
            box.fill.solid()
            box.fill.fore_color.rgb = SOFT
            box.line.fill.background()
            box.shadow.inherit = False
            if rate is not None:
                label, value = rate["label"], _pct(rate)
                sub = f"{rate['x']}/{rate['n']} · 上期 {_pct(rate['previous'])}"
                note = f"{_pp(rate['change_pp'])} · {'显著' if rate['significant'] else '不显著'}"
            else:
                label, value = "平均排名", "—" if rank["value"] is None else str(rank["value"])
                sub = f"{rank['n']} 条提及 · 上期 {rank['previous'] if rank['previous'] is not None else '—'}"
                note = "名次越小越好"
            pad = Inches(0.2)
            self._box(slide, left + pad, top + pad, width - 2 * pad, Inches(0.4), label, 14, color=MUTED)
            self._box(slide, left + pad, top + Inches(0.6), width - 2 * pad, Inches(0.8), value, 32, bold=True)
            self._box(slide, left + pad, top + Inches(1.45), width - 2 * pad, Inches(0.4), sub, 11, color=MUTED)
            self._box(slide, left + pad, top + Inches(1.85), width - 2 * pad, Inches(0.4), note, 11, color=MUTED)
        lines = [f"有效回答 {m['answers']} 条（上期 {m['previous_answers']} 条）"
                 + ("；本期有平台没跑完，数据不完整，结论仅供参考" if m["incomplete"] else "")]  # fmt: skip
        ctl = snap.get("control")
        lines.append(
            f"对照组基线（不做优化的同类问题）：提及率 {_pct(ctl['mention_rate'])}，上期 "
            f"{_pct(ctl['previous_mention_rate'])}，变化 {_pp(ctl['change_pp'])}"
            if ctl else "本期对照组没有数据，无法扣除大盘波动"
        )  # fmt: skip
        lines.append("「显著」= 两期样本都足够、且变化超出正常波动；不显著的变化应视为基本持平")
        tf = self._box(slide, MARGIN, Inches(4.3), WIDTH - 2 * MARGIN, Inches(2.2), lines[0], 14)
        for line in lines[1:]:
            p = tf.add_paragraph()
            p.space_before = Pt(8)
            _run(p, line, 14, color=INK if "对照组" in line else MUTED)

    def trend(self, snap: dict[str, Any]) -> None:
        points = snap["trend"]
        if not points:
            return
        slide = self._slide("提及率趋势")
        data = CategoryChartData(number_format="0.0%")
        data.categories = [p["run_date"][5:] for p in points]
        data.add_series("7 日滚动", [p["rolling_mention_rate"]["value"] for p in points])
        data.add_series("当日", [p["mention_rate"]["value"] for p in points])
        frame = slide.shapes.add_chart(XL_CHART_TYPE.LINE, MARGIN, Inches(1.4), WIDTH - 2 * MARGIN, Inches(4.9), data)
        chart = frame.chart
        chart.has_legend, chart.legend.position, chart.legend.include_in_layout = True, XL_LEGEND_POSITION.TOP, False
        chart.font.size, chart.font.name = Pt(11), FONT
        axis = chart.value_axis
        axis.tick_labels.number_format, axis.tick_labels.number_format_is_linked = "0%", False
        axis.has_major_gridlines = True
        axis.major_gridlines.format.line.color.rgb = LINE
        rolling, day = chart.plots[0].series
        rolling.format.line.color.rgb, rolling.format.line.width, rolling.smooth = ACCENT, Pt(2.5), False
        day.format.line.color.rgb, day.format.line.width, day.smooth = MUTED, Pt(1), False
        note = "单日样本少、波动大，看趋势以 7 日滚动为准"
        if snap.get("breaks"):
            note += "；数据口径调整：" + "、".join(snap["breaks"]) + "（前后数值不宜直接比较）"
        self._box(slide, MARGIN, Inches(6.4), WIDTH - 2 * MARGIN, Inches(0.4), note, 11, color=MUTED)

    def _table(self, slide, header: list[str], rows: list[list[str]], top, widths: list[float],
               bold_rows: set[int] = frozenset()) -> None:  # fmt: skip
        shape = slide.shapes.add_table(len(rows) + 1, len(header), MARGIN, top, WIDTH - 2 * MARGIN,
                                       Inches(0.42) * (len(rows) + 1))  # fmt: skip
        table = shape.table
        total = sum(widths)
        for i, w in enumerate(widths):
            table.columns[i].width = int((WIDTH - 2 * MARGIN) * w / total)
        for r, values in enumerate([header, *rows]):
            for c, value in enumerate(values):
                cell = table.cell(r, c)
                cell.text = ""
                p = cell.text_frame.paragraphs[0]
                _run(p, value, 12, bold=r == 0 or (r - 1) in bold_rows, color=MUTED if r == 0 else INK)
                cell.fill.solid()
                cell.fill.fore_color.rgb = SOFT if r == 0 else RGBColor(0xFF, 0xFF, 0xFF)

    def platforms(self, snap: dict[str, Any]) -> None:
        rows = [[p["name"], str(p["answers"]), _pct_xn(p["mention_rate"]), _pct_xn(p["top3_rate"]),
                 _pct_xn(p["negative_rate"]), _num(p["avg_rank"])]
                for p in snap["by_platform"]]  # fmt: skip
        if ctl := snap.get("control"):
            rows.append(["对照组（基线）", str(ctl["answers"]), _pct_xn(ctl["mention_rate"]), _pct_xn(ctl["top3_rate"]),
                         _pct_xn(ctl["negative_rate"]), _num(ctl["avg_rank"])])  # fmt: skip
        if not rows:
            return
        for i in range(0, len(rows), ROWS_PER_TABLE):
            slide = self._slide("按平台拆分" + ("（续）" if i else ""))
            self._table(slide, ["AI 平台", "有效回答", "提及率", "Top3 率", "负面率", "平均排名"],
                        rows[i:i + ROWS_PER_TABLE], Inches(1.5), [2.2, 1.2, 2, 2, 2, 1.2])  # fmt: skip

    def competitors(self, snap: dict[str, Any]) -> None:
        comps = snap["competitors"]
        if not comps:
            return
        slide = self._slide("竞品排名")
        rows = [[str(i), c["name"] + ("（本品）" if c["kind"] == "own" else ""), _pct_xn(c["appearance"]),
                 _num(c["avg_rank"]), str(c["top1"]), str(c["top3"])] for i, c in enumerate(comps, 1)]  # fmt: skip
        own = {i for i, c in enumerate(comps) if c["kind"] == "own"}
        self._table(slide, ["名次", "品牌", "出现在回答里", "平均排名", "排第一", "排前三"], rows, Inches(1.5),
                    [0.8, 3, 2.4, 1.4, 1.2, 1.2], own)  # fmt: skip
        self._box(slide, MARGIN, Inches(6.4), WIDTH - 2 * MARGIN, Inches(0.4),
                  "按出现在 AI 回答里的次数排序；平均排名只统计被提到时的名次", 11, color=MUTED)  # fmt: skip

    def actions(self, snap: dict[str, Any]) -> None:
        cited = {c["url"]: c for c in snap["cited"]}
        rows = [[a["title"] or a["url"], a["published"], str(cited.get(a["url"], {}).get("cited", 0))]
                for a in snap["actions"]]  # fmt: skip
        slide = self._slide("本期发布的内容")
        if not rows:
            self._box(slide, MARGIN, Inches(1.5), WIDTH - 2 * MARGIN, Inches(0.5), "本期没有发布内容", 16, color=MUTED)
        else:
            self._table(slide, ["标题", "发布日期", "本期被 AI 引用"], rows[:ROWS_PER_TABLE], Inches(1.5),
                        [7, 1.6, 1.6])  # fmt: skip
        others = [c for c in snap["cited"] if c["url"] not in {a["url"] for a in snap["actions"]}]
        if others:
            names = "、".join(f"《{c['title'] or c['url']}》被引用 {c['cited']} 次" for c in others[:5])
            self._box(slide, MARGIN, Inches(6.1), WIDTH - 2 * MARGIN, Inches(0.6), f"往期内容本期仍被 AI 引用：{names}",
                      11, color=MUTED)  # fmt: skip

    def effects(self, snap: dict[str, Any]) -> None:
        effects = snap["effects"]
        if not effects:
            return
        slide = self._slide("效果：发文前后对比（已扣除对照组）")
        rows = [[e["title"] or e["url"], e["published"], _pct_xn(e["before"]), _pct_xn(e["after"]),
                 _pp(e["control_change_pp"]), _pp(e["net_change_pp"]), CONFIDENCE.get(e["confidence"], e["confidence"])]
                for e in effects[:ROWS_PER_TABLE]]  # fmt: skip
        self._table(slide, ["标题", "发布", "发文前提及率", "发文后提及率", "对照组变化", "净变化", "置信度"], rows,
                    Inches(1.5), [4, 1.3, 1.9, 1.9, 1.5, 1.5, 1.6])  # fmt: skip
        self._box(slide, MARGIN, Inches(6.3), WIDTH - 2 * MARGIN, Inches(0.5),
                  "发文前 7 天对比发文后 14 天；净变化 = 提及率变化 − 对照组同期变化。"
                  "观察期未满、样本不足或同期有别的内容时置信度降为低",
                  11, color=MUTED)  # fmt: skip

    def text(self, heading: str, blocks: list[tuple[str, str]]) -> None:
        pages: list[list[tuple[str, str]]] = [[]]
        used = 0
        chunk = CHARS_PER_LINE * (LINES_PER_SLIDE - 2)  # 一段长到一页放不下就按字数切开
        blocks = [(kind, text[i : i + chunk]) for kind, text in blocks for i in range(0, len(text), chunk)]
        for block in blocks:
            need = _lines(block[1]) + (1 if block[0] == "h" else 0)
            if used + need > LINES_PER_SLIDE and pages[-1]:
                pages.append([])
                used = 0
            pages[-1].append(block)
            used += need
        for i, page in enumerate(pages):
            slide = self._slide(heading + ("（续）" if i else ""))
            tf = slide.shapes.add_textbox(MARGIN, Inches(1.4), WIDTH - 2 * MARGIN, Inches(5.4)).text_frame
            tf.word_wrap = True
            for j, (kind, text) in enumerate(page):
                p = tf.paragraphs[0] if j == 0 else tf.add_paragraph()
                p.space_before = Pt(10 if kind == "h" else 6)
                if kind == "li":
                    _rich(p, "• " + text, 16)
                elif kind == "h":
                    _run(p, text, 17, bold=True)
                else:
                    _rich(p, text, 16)


def _pct(r: dict[str, Any] | None) -> str:
    return "—" if not r or not r["n"] else f"{r['value'] * 100:.1f}%"


def _pct_xn(r: dict[str, Any] | None) -> str:
    return "—" if not r or not r["n"] else f"{r['value'] * 100:.1f}%（{r['x']}/{r['n']}）"


def _pp(v: float | None) -> str:
    return "—" if v is None else f"{v:+.1f} 个百分点"


def _num(v: float | None) -> str:
    return "—" if v is None else f"{v:g}"
