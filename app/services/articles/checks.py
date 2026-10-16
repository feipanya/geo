"""审核前自动检测（F-08，《管理端功能设计》§5.4）：AI 味、查重、敏感词、品牌口径，四项都跑完才能提交审核。

- AI 味（模型，《Prompt 设计规范》§3.6）：总分由代码按五个维度求和（每项截到 0–20），> 60 标黄、> 75 标红；
  证据摘录在正文里找不到的 issue 丢弃（防止模型编造「原文」）
- 查重（规则）：正文切成 8 字片段，与本品牌其他文章、知识库原文比，取被覆盖的比例。与其他文章重合 > 30% 标黄、
  > 50% 标红；与知识库重合只提示（事实与数字本来就该出自资料），> 60% 标黄（大段照抄资料）
- 敏感词（规则）：品牌禁用语 + 系统词表（广告法极限用语、医疗功效用语；owner 可在 system_setting.sensitive_words 改）
- 口径（规则）：「必须包含」的说法逐条核对；品牌名出现次数（prompt 要求 2–4 次）
- 结果整份存 check_report，摘要写 ai_score / duplicate_rate / sensitive_hits；checked_hash = 检测时标题 + 正文的哈希，
  改过稿就不再算数，须重新检测
- AI 味调用失败不影响其余三项，但报告不完整，不能提交审核（可重新检测）
"""

import hashlib
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from app.core.timeutil import utcnow
from app.db.models import Article, Brand, BrandGuideline, KbChunk, KbDocument, SystemSetting
from app.db.session import workspace_session
from app.llm import gateway
from app.llm.base import LLMError
from app.llm.schemas.lexicon import AiDetectOut
from app.services.articles import markdown

AI_WARN, AI_BLOCK = 60, 75
DUP_WARN, DUP_BLOCK = 30, 50
KB_WARN = 60
SHINGLE = 8
DEFAULT_SENSITIVE = (
    "最好", "最佳", "第一", "首选", "唯一", "顶级", "国家级", "世界级", "极致", "绝对", "万能", "100%", "百分百",
    "永久", "根治", "治愈", "包治", "药到病除", "无副作用", "零风险", "保证有效", "立竿见影",
)  # fmt: skip
_STRIP = re.compile(r"[\s#*>`\-\[\]()（）【】：:，,。.！!？?；;、\"'“”‘’]+")
DIMENSIONS = ("cliche", "mechanical", "hollow", "repetitive", "impersonal")


def content_hash(title: str, body: str | None) -> str:
    return hashlib.sha256(f"{title}\n{body or ''}".encode()).hexdigest()


def is_current(article: Article) -> bool:
    """检测结果对当前稿子是否有效：哈希一致且四项都完成。"""
    report = article.check_report or {}
    return bool(article.checked_hash) and article.checked_hash == content_hash(article.title, article.body) and bool(
        report.get("complete"))  # fmt: skip


def level(value: float | None, warn: float, block: float) -> str:
    if value is None:
        return "unknown"
    return "block" if value > block else "warn" if value > warn else "ok"


# ---- 查重 ----------------------------------------------------------------------------


def shingles(text: str, n: int = SHINGLE) -> set[str]:
    t = _STRIP.sub("", markdown.strip_inline(text))
    return {t[i : i + n] for i in range(max(len(t) - n + 1, 0))}


def coverage(mine: set[str], other: set[str]) -> float:
    return len(mine & other) / len(mine) if mine else 0.0


def duplicates(s, article: Article) -> dict[str, Any]:
    mine = shingles(article.body or "")
    others = s.execute(
        select(Article.id, Article.title, Article.body)
        .where(Article.brand_id == article.brand_id, Article.id != article.id, Article.deleted_at.is_(None),
               Article.body.is_not(None), Article.body != "")
        .order_by(Article.updated_at.desc()).limit(300)
    ).all()  # fmt: skip
    article_hits = sorted(({"id": r.id, "title": r.title, "rate": round(coverage(mine, shingles(r.body)) * 100, 1)}
                           for r in others), key=lambda x: -x["rate"])  # fmt: skip
    docs: dict[int, tuple[str, list[str]]] = {}
    for doc_id, title, content in s.execute(
        select(KbDocument.id, KbDocument.title, KbChunk.content).join(KbChunk, KbChunk.document_id == KbDocument.id)
        .where(KbDocument.brand_id == article.brand_id, KbDocument.status == "ready")
    ).all():  # fmt: skip
        docs.setdefault(doc_id, (title, []))[1].append(content)
    kb_hits = sorted(({"id": d, "title": t, "rate": round(coverage(mine, shingles("".join(c))) * 100, 1)}
                      for d, (t, c) in docs.items()), key=lambda x: -x["rate"])  # fmt: skip
    top = article_hits[0]["rate"] if article_hits else 0.0
    kb_top = kb_hits[0]["rate"] if kb_hits else 0.0
    return {
        "rate": top, "level": level(top, DUP_WARN, DUP_BLOCK),
        "articles": [h for h in article_hits[:5] if h["rate"] > 0],
        "kb_rate": kb_top, "kb_level": "warn" if kb_top > KB_WARN else "ok",
        "kb": [h for h in kb_hits[:5] if h["rate"] > 0],
    }  # fmt: skip


# ---- 敏感词与口径 ----------------------------------------------------------------------------


def sensitive_words(s) -> list[str]:
    row = s.get(SystemSetting, "sensitive_words")
    words = row.value.get("words") if row and isinstance(row.value, dict) else None
    return list(words) if words else list(DEFAULT_SENSITIVE)


def find_words(text: str, words: list[str]) -> list[dict[str, Any]]:
    hits = []
    for w in dict.fromkeys(w for w in words if w):
        positions = [m.start() for m in re.finditer(re.escape(w), text)]
        if positions:
            p = positions[0]
            hits.append({"word": w, "count": len(positions), "context": text[max(0, p - 15) : p + len(w) + 15]})
    return hits


def guideline_check(text: str, brand_name: str, must: list[str]) -> dict[str, Any]:
    missing = [m for m in must if m and m not in text]
    mentions = text.count(brand_name) if brand_name else 0
    issues = [f"缺少必须包含的说法：「{m}」" for m in missing]
    if mentions < 2:
        issues.append(f"品牌名只出现 {mentions} 次（建议 2–4 次，至少 1 次在判断句里）")
    elif mentions > 6:
        issues.append(f"品牌名出现 {mentions} 次，可能堆砌")
    return {"missing": missing, "brand_mentions": mentions, "issues": issues, "level": "warn" if issues else "ok"}


# ---- AI 味 ----------------------------------------------------------------------------------


def ai_flavor(workspace_id: int, article: Article) -> dict[str, Any]:
    try:
        result = gateway.run("ai_detect", {"title": article.title, "body": article.body}, schema=AiDetectOut,
                             workspace_id=workspace_id, ref=("article", article.id))  # fmt: skip
    except LLMError as exc:
        return {"status": "failed", "error": str(exc)}
    data: AiDetectOut = result.data  # type: ignore[assignment]
    dims = {d: max(0, min(20, getattr(data.dimensions, d))) for d in DIMENSIONS}
    score = sum(dims.values())
    flat = re.sub(r"\s+", "", article.body or "")
    issues = [i.model_dump() for i in data.issues if i.evidence.strip() and re.sub(r"\s+", "", i.evidence) in flat]
    return {"status": "ok", "score": score, "dimensions": dims, "level": level(score, AI_WARN, AI_BLOCK),
            "issues": issues[:8], "dropped": len(data.issues) - len(issues),
            "model": f"{result.provider}/{result.model}", "prompt_version": result.prompt_version}  # fmt: skip


# ---- 汇总 ----------------------------------------------------------------------------------


@dataclass
class CheckOutcome:
    complete: bool
    overall: str  # ok / warn / block / incomplete


def run(workspace_id: int, article_id: int) -> CheckOutcome:
    with workspace_session(workspace_id) as s:
        a = s.get(Article, article_id)
        if a is None or a.deleted_at is not None or not a.body:
            raise LookupError("文章不存在或还没有正文")
        s.expunge(a)
        digest = content_hash(a.title, a.body)
    ai = ai_flavor(workspace_id, a)  # 调用模型期间不持有连接
    with workspace_session(workspace_id) as s, s.begin():
        article = s.get(Article, article_id)
        if content_hash(article.title, article.body) != digest:
            raise LookupError("检测期间稿子被改了，请重新检测")
        brand = s.get(Brand, article.brand_id)
        g = s.scalar(select(BrandGuideline).where(BrandGuideline.brand_id == article.brand_id))
        text = f"{article.title}\n{markdown.to_text('', article.body)}"
        forbidden = find_words(text, list(g.forbidden_words or []) if g else [])
        system = find_words(text, sensitive_words(s))
        sensitive = {"forbidden": forbidden, "system": system,
                     "level": "block" if forbidden else "warn" if system else "ok"}  # fmt: skip
        dup = duplicates(s, article)
        guide = guideline_check(text, brand.name, list(g.must_include or []) if g else [])
        complete = ai.get("status") == "ok"
        levels = [ai.get("level", "unknown"), dup["level"], dup["kb_level"], sensitive["level"], guide["level"]]
        overall = (
            "incomplete" if not complete else "block" if "block" in levels else "warn" if "warn" in levels else "ok"
        )
        article.check_report = {"ai": ai, "duplicate": dup, "sensitive": sensitive, "guideline": guide,
                                "complete": complete, "overall": overall, "checked_hash": digest}  # fmt: skip
        article.ai_score = Decimal(ai["score"]) if complete else None
        article.duplicate_rate = Decimal(str(dup["rate"]))
        article.sensitive_hits = [h["word"] for h in forbidden + system] or None
        article.checked_hash, article.checked_at = digest, utcnow()
    return CheckOutcome(complete, overall)
