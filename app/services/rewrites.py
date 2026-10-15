"""改写模式分析（E-02，《管理端功能设计》§5.1）：同一问题在不同平台被改写成什么、各平台的改写习惯。

模型把问题改写成什么词去搜，决定了它搜到谁、引用谁；平台之间差异往往很大，内容要分平台对齐。
- 模式按规则识别（零成本）：推荐 / 榜单、对比、评测 / 口碑、价格、带年份、方法 / 教程、带本品名、带竞品名、照搬原问题。
  一个检索词可以同时命中多个模式
- 占比一律给 x/n（命中的检索词数 / 该平台检索词总数），样本不足不下结论
- 结论按规则生成：某平台某模式的占比比其他平台平均高出 15 个百分点以上、且样本 ≥ 20 才写
"""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    ("ranking", "推荐 / 榜单", re.compile(r"推荐|排行|排名|榜|哪个好|哪家好|哪款好|十大|前十|top\s?\d*", re.I)),
    ("compare", "对比", re.compile(r"对比|比较|区别|\bvs\b|哪个更|还是", re.I)),
    ("review", "评测 / 口碑", re.compile(r"评测|测评|评价|口碑|怎么样|好不好|靠谱|值得|真实")),
    ("price", "价格", re.compile(r"价格|多少钱|性价比|便宜|价位|预算|优惠")),
    ("year", "带年份", re.compile(r"20\d{2}")),
    ("howto", "方法 / 教程", re.compile(r"怎么|如何|方法|教程|步骤|攻略|注意")),
]
LABELS = {key: label for key, label, _ in PATTERNS} | {
    "own_brand": "带本品名", "competitor": "带竞品名", "verbatim": "照搬原问题",
}  # fmt: skip
MIN_SAMPLE = 20
MIN_GAP = 0.15
_SPACE = re.compile(r"\s+")


def _squash(text: str) -> str:
    return _SPACE.sub("", text).lower()


def classify(keyword: str, question: str, own: list[str], competitors: list[str]) -> set[str]:
    hits = {key for key, _, rx in PATTERNS if rx.search(keyword)}
    low = keyword.lower()
    if any(t.lower() in low for t in own):
        hits.add("own_brand")
    if any(t.lower() in low for t in competitors):
        hits.add("competitor")
    k, q = _squash(keyword), _squash(question)
    if k and q and (k in q or q in k) and min(len(k), len(q)) / max(len(k), len(q)) >= 0.8:
        hits.add("verbatim")
    return hits


@dataclass
class PlatformPattern:
    platform_code: str
    answers: int
    keywords: int  # 检索词总数（一条回答里同一个词算一次）
    avg_per_answer: float
    avg_length: float
    counts: dict[str, int] = field(default_factory=dict)  # 模式 → 命中的检索词数


@dataclass
class QuestionOverlap:
    question_id: int
    shared: list[str]  # 两个及以上平台都用过的词
    union: int  # 各平台检索词的并集大小


@dataclass
class RewriteReport:
    platforms: list[PlatformPattern]
    overlaps: dict[int, QuestionOverlap]
    insights: list[str]


def analyze(rows: list[Any], questions: dict[int, str], own: list[str], competitors: list[str],
            names: dict[str, str]) -> RewriteReport:  # fmt: skip
    """rows：analysis.keyword_rows 的明细（每条回答的每个检索词一行）。"""
    per_platform: dict[str, PlatformPattern] = {}
    answers: dict[str, set[int]] = defaultdict(set)
    lengths: dict[str, int] = Counter()
    sets: dict[int, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for r in rows:
        p = per_platform.setdefault(r.platform_code, PlatformPattern(r.platform_code, 0, 0, 0, 0, Counter()))
        p.keywords += 1
        answers[r.platform_code].add(r.answer_id)
        lengths[r.platform_code] += len(r.keyword)
        for hit in classify(r.keyword, questions.get(r.question_id, ""), own, competitors):
            p.counts[hit] += 1
        sets[r.question_id][r.platform_code].add(r.keyword)
    for code, p in per_platform.items():
        p.answers = len(answers[code])
        p.avg_per_answer = round(p.keywords / p.answers, 1) if p.answers else 0
        p.avg_length = round(lengths[code] / p.keywords, 1) if p.keywords else 0
        p.counts = dict(p.counts)
    overlaps = {}
    for qid, by_platform in sets.items():
        seen: Counter[str] = Counter()
        for words in by_platform.values():
            seen.update(words)
        overlaps[qid] = QuestionOverlap(qid, sorted(k for k, n in seen.items() if n >= 2), len(seen))
    platforms = sorted(per_platform.values(), key=lambda p: p.platform_code)
    return RewriteReport(platforms, overlaps, _insights(platforms, names))


def _insights(platforms: list[PlatformPattern], names: dict[str, str]) -> list[str]:
    sized = [p for p in platforms if p.keywords >= MIN_SAMPLE]
    if len(sized) < 2:
        return []
    out = []
    for key in LABELS:
        shares = {p.platform_code: p.counts.get(key, 0) / p.keywords for p in sized}
        for p in sized:
            others = [v for code, v in shares.items() if code != p.platform_code]
            avg = sum(others) / len(others)
            if shares[p.platform_code] - avg >= MIN_GAP:
                x = p.counts.get(key, 0)
                out.append(
                    f"{names.get(p.platform_code, p.platform_code)}的检索词 {x}/{p.keywords} 是「{LABELS[key]}」"
                    f"（{shares[p.platform_code]:.0%}，其他平台平均 {avg:.0%}）：给这个平台的内容要对齐这类说法"
                )
    return out
