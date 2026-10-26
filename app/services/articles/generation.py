"""文章生成（F-05 / F-06，《Prompt 设计规范》§3.3）：四种入口都带上下文，不让人从空白开始。

- 入口：运营建议、检索词缺口、负面词三类内容任务（M3 一键动作建的 draft 文章），以及手动新建
- 自动携带：目标问题、模型实际检索词（该问题近 30 天各平台的检索词按频次 + 任务目标词）、知识库片段（RAG）、
  品牌口径与禁用语、目标平台写法、诊断结论或要覆盖的负面认知
- 模型初稿写一条 generated 修改留痕（快照），之后的人工修改与它对比，就是「修改量」（H-15）
- 解析不合格（没有标题、正文不到目标字数一半）按失败处理，不写进文章
- 调用模型期间不持有数据库连接
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select, text

from app.core.timeutil import biz_date, utcnow
from app.db.models import Article, ArticleRevision, Brand, BrandGuideline, Question
from app.db.session import workspace_session
from app.llm import gateway
from app.services.articles import markdown
from app.services.knowledge import retrieval

DEFAULT_WORDS = 1500
KEYWORD_DAYS = 30
MAX_KEYWORDS = 12
PLATFORM_LABEL = {
    "wechat_mp": "微信公众号", "zhihu": "知乎", "baijiahao": "百家号", "toutiao": "今日头条",
    "official_site": "官网", "bilibili": "B 站专栏", "other": "其他",
}  # fmt: skip
PLATFORM_RULES = {
    "wechat_mp": "标题 20 字以内；开头三行内给出结论；段落短、适合手机阅读；小标题用短句；结尾不硬广",
    "zhihu": "像回答问题一样先给结论再分点论证；用具体做法和经验口吻，避免营销腔；可用加粗突出关键判断",
    "baijiahao": "标题自然包含搜索词；信息型开头；小标题清楚，利于百度收录",
    "toutiao": "标题有信息量但不做标题党；前 100 字讲清重点",
    "official_site": "专业准确，可以写产品参数、适用人群与常见问题",
    "bilibili": "口语化，可以带个人体验与对比",
}  # fmt: skip


class GenerationError(Exception):
    """给任务失败原因看的。"""


@dataclass
class Context:
    variables: dict[str, Any]
    query: str
    keywords: list[str]
    brand_id: int


def question_keywords(s, question_id: int, limit: int = MAX_KEYWORDS) -> list[str]:
    """该问题近 30 天各平台的实际检索词，按出现次数排。"""
    rows = s.execute(text("""
        SELECT lower(btrim(k)) AS kw, count(*) AS n
        FROM raw_answer ra CROSS JOIN LATERAL unnest(ra.search_keywords) AS k
        WHERE ra.question_id = :q AND ra.run_date >= :start AND btrim(k) <> ''
        GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT :limit
    """), {"q": question_id, "start": biz_date() - timedelta(days=KEYWORD_DAYS), "limit": limit}).all()  # fmt: skip
    return [r.kw for r in rows]


def background_of(article: Article) -> tuple[str | None, str | None]:
    """(写作背景, 要覆盖的认知)：从内容任务的来源上下文里取。"""
    ref = article.source_ref or {}
    if article.source_type == "operation_suggestion":
        sg = ref.get("suggestion") or {}
        parts = [f"运营建议：{sg.get('text')}" if sg.get("text") else None,
                 f"诊断：{sg.get('rationale')}" if sg.get("rationale") else None]  # fmt: skip
        return "；".join(p for p in parts if p) or None, None
    if article.source_type == "negative_keyword":
        kw = ref.get("keyword")
        questions = "、".join(q for q in ref.get("questions") or [] if q)
        bg = f"AI 回答里出现了对品牌「{kw}」的负面评价" + (f"，涉及的问题：{questions}" if questions else "")
        return bg, f"针对「{kw}」的顾虑，用事实、数据与具体做法说明真实情况，不回避、不攻击他人"
    if article.source_type == "keyword_gap":
        kw = ref.get("keyword")
        plats = "、".join(ref.get("platforms") or [])
        return (f"AI 平台{('（' + plats + '）') if plats else ''}回答时会用「{kw}」去搜索，"
                f"出现 {ref.get('occurrence', 0)} 次，但搜到的信源里没有我们的内容"), None  # fmt: skip
    return None, None


def build_context(s, article: Article, params: dict[str, Any]) -> Context:
    brand = s.get(Brand, article.brand_id)
    question = s.get(Question, article.target_question_id) if article.target_question_id else None
    qtext = question.text if question else ((article.source_ref or {}).get("questions") or [None])[0] or article.title
    keywords: list[str] = []
    for kw in [*(params.get("keywords") or []), *(article.target_keywords or []),
               *(question_keywords(s, question.id) if question else [])]:  # fmt: skip
        if kw and kw.strip() and kw.strip() not in keywords:
            keywords.append(kw.strip())
    keywords = keywords[:MAX_KEYWORDS]
    g = s.scalar(select(BrandGuideline).where(BrandGuideline.brand_id == article.brand_id))
    platform = params.get("platform") or article.target_platform
    background, target_message = background_of(article)
    variables = {
        "question": qtext, "search_keywords": "、".join(keywords), "brand_name": brand.name,
        "brand_tone": g.tone if g else None, "must_include": "；".join(g.must_include or []) if g else None,
        "forbidden_words": "、".join(g.forbidden_words or []) if g else None,
        "platform": PLATFORM_LABEL.get(platform or "", platform), "platform_rules": PLATFORM_RULES.get(platform or ""),
        "target_message": params.get("target_message") or target_message, "background": background,
        "word_count": int(params.get("word_count") or article.word_count or DEFAULT_WORDS), "rag_chunks": None,
    }  # fmt: skip
    return Context(variables, qtext, keywords, article.brand_id)


def create_manual(workspace_id: int, brand_id: int, *, question_id: int | None, title: str, keywords: list[str],
                  platform: str | None, word_count: int | None, user_id: int | None) -> Article:  # fmt: skip
    """手动入口：先建一篇空草稿再生成。自己开会话并提交，派发的任务（测试里同步执行）才读得到。"""
    with workspace_session(workspace_id) as s, s.begin():
        a = Article(workspace_id=workspace_id, brand_id=brand_id, status="draft", source_type="manual",
                    title=title[:200], source_ref={"from": "manual"}, target_question_id=question_id,
                    target_keywords=keywords, target_platform=platform, word_count=word_count,
                    created_by=user_id)  # fmt: skip
        s.add(a)
        s.flush()
        s.expunge(a)
    return a


def rag_text(hits: list[retrieval.Hit]) -> str:
    return "\n".join(f"[{i}] 《{h.title}》{h.heading or ''}：{h.content}" for i, h in enumerate(hits, 1))


@dataclass
class Outcome:
    article_id: int
    chars: int
    rag_mode: str
    images: int


def generate(workspace_id: int, article_id: int, params: dict[str, Any], user_id: int | None) -> Outcome:
    with workspace_session(workspace_id) as s:
        article = s.get(Article, article_id)
        if article is None or article.deleted_at is not None:
            raise GenerationError("文章不存在或已删除")
        if article.status not in ("draft", "rejected"):
            raise GenerationError("只有草稿和被打回的文章能重新生成")
        ctx = build_context(s, article, params)
    found = retrieval.search_detached(workspace_id, ctx.brand_id, ctx.query, keywords=ctx.keywords)
    ctx.variables["rag_chunks"] = rag_text(found.hits) or None
    result = gateway.run("article_gen", ctx.variables, workspace_id=workspace_id, ref=("article", article_id))
    try:
        parsed = markdown.parse_generated(result.text)
    except markdown.ParseError as exc:
        raise GenerationError(f"模型输出不合格：{exc}") from exc
    words = int(ctx.variables["word_count"])
    chars = markdown.char_count(parsed.body)
    if chars < words // 2:
        raise GenerationError(f"正文只有 {chars} 字，不到目标 {words} 字的一半")
    with workspace_session(workspace_id) as s, s.begin():
        article = s.get(Article, article_id)
        if article.status not in ("draft", "rejected"):  # 调用模型期间可能被提交审核
            raise GenerationError("生成期间文章状态变了，结果没有写入")
        article.title, article.body, article.alt_titles = parsed.title, parsed.body, parsed.alt_titles
        article.images = parsed.images
        article.rag_refs = [{"chunk_id": h.chunk_id, "document_id": h.document_id, "title": h.title,
                             "heading": h.heading, "score": h.score} for h in found.hits]  # fmt: skip
        article.prompt_version, article.model = result.prompt_version, f"{result.provider}/{result.model}"
        article.target_platform = params.get("platform") or article.target_platform
        article.word_count = words
        article.target_keywords = article.target_keywords or ctx.keywords[:5]
        article.status, article.updated_at = "draft", utcnow()
        article.checked_hash = article.checked_at = article.check_report = None
        add_revision(s, article, kind="generated", user_id=user_id, previous=None,
                     note=f"{result.provider}/{result.model} · prompt {result.prompt_version}")  # fmt: skip
    return Outcome(article_id, chars, found.mode, len(parsed.images))


def snapshot_of(article: Article) -> str:
    return f"# {article.title}\n\n{article.body or ''}"


def add_revision(s, article: Article, *, kind: str, user_id: int | None, previous: str | None,
                 note: str | None = None) -> ArticleRevision:  # fmt: skip
    """写一条修改留痕：快照 + 与上一版的 diff 与按字计的增删量（generated 的增删量记 0：初稿不算修改）。"""
    from app.services.articles import editing

    current = snapshot_of(article)
    no = (
        s.scalar(select(func.max(ArticleRevision.revision_no)).where(ArticleRevision.article_id == article.id)) or 0
    ) + 1
    diff, added, removed = ("", 0, 0) if previous is None else editing.diff_stats(previous, current)
    rev = ArticleRevision(workspace_id=article.workspace_id, article_id=article.id, revision_no=no, kind=kind,
                          diff=diff or None, snapshot=current, chars_added=added, chars_removed=removed,
                          edited_by=user_id, note=note)  # fmt: skip
    s.add(rev)
    return rev
