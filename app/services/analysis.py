"""四象限诊断与信源统计（E-01，《技术方案》§3.2，《数据库设计》§7）——纯规则，零 LLM 成本。

以「我的内容」（owner_type = own）为视角，每条回答落入一个象限：
- ideal            我的内容被引用（∈ citation），且品牌被提及
- cited_no_brand   我的内容被引用，但品牌没被提及 —— 内容被采信、品牌隐形
- found_not_cited  我的内容被搜到（∈ reference）但没被引用 —— 说服力不足
- not_found        我的内容没被搜到 —— 收录或权重问题

「理想态」原文是「被引用且排名靠前」。这里按「被引用且已提及」判定，排名单独展示，
这样四个象限互斥且完整，任何一条回答都只落在一个格子里。
"""

from datetime import date

from sqlalchemy import and_, case, func, select, text
from sqlalchemy.orm import Session

from app.db.models import AnswerReference, ArticleUrl, Brand, BrandAlias, Competitor, CompetitorAlias, Question
from app.services.metrics import AE, answer_effective

QUADRANTS = ("ideal", "cited_no_brand", "found_not_cited", "not_found")


def ref_stats(start: date, end: date):
    """每条回答的信源计数（子查询）。按 run_date 过滤，分区裁剪才生效。"""
    own = AnswerReference.owner_type == "own"
    comp = AnswerReference.owner_type == "competitor"
    cited = AnswerReference.is_cited
    return (
        select(
            AnswerReference.answer_id.label("answer_id"),
            AnswerReference.run_date.label("run_date"),
            func.count().label("total"),
            func.count().filter(cited).label("cited"),
            func.count().filter(own).label("own"),
            func.count().filter(own & cited).label("own_cited"),
            func.count().filter(comp).label("competitor"),
            func.count().filter(comp & cited).label("competitor_cited"),
            func.count().filter(AnswerReference.owner_type == "third").label("third"),
        )
        .where(AnswerReference.run_date.between(start, end))
        .group_by(AnswerReference.answer_id, AnswerReference.run_date)
        .subquery("refs")
    )


def quadrant_case(own_cited, own, mention_position):
    """回答级象限。own_cited / own 来自 ref_stats 的左连接，可能为 NULL。"""
    oc, o = func.coalesce(own_cited, 0), func.coalesce(own, 0)
    return case(
        (and_(oc > 0, mention_position.is_not(None)), "ideal"),
        (oc > 0, "cited_no_brand"),
        (o > 0, "found_not_cited"),
        else_="not_found",
    )


def reference_quadrant(owner_type: str | None, is_cited: bool, mentioned: bool) -> str | None:
    """单条信源的象限，只对我的内容有意义（《API 接口规范》§5 answers/{id} 示例）。"""
    if owner_type != "own":
        return None
    if is_cited:
        return "ideal" if mentioned else "cited_no_brand"
    return "found_not_cited"


def brand_terms(s: Session, brand_id: int) -> tuple[list[str], list[str]]:
    """问答原文里要高亮的词：(本品牌名与别名, 竞品名与别名)，长词在前避免短词先吃掉。"""
    brand = s.get(Brand, brand_id)
    own = {brand.name, *s.scalars(select(BrandAlias.alias).where(BrandAlias.brand_id == brand_id))}
    comp_rows = s.execute(
        select(Competitor.id, Competitor.name).where(Competitor.brand_id == brand_id, Competitor.deleted_at.is_(None))
    ).all()
    comp = {name for _, name in comp_rows}
    if comp_rows:
        comp |= set(
            s.scalars(
                select(CompetitorAlias.alias).where(CompetitorAlias.competitor_id.in_([cid for cid, _ in comp_rows]))
            )
        )
    by_len = lambda terms: sorted((t for t in terms if t), key=lambda t: (-len(t), t))  # noqa: E731
    return by_len(own), by_len(comp - own)


# ---- E-01 四象限汇总 -------------------------------------------------------------


def quadrant_counts(s: Session, f, group_by: str | None = None) -> dict[str | int | None, dict[str, int]]:
    """按回答统计四象限。f 是 metrics.Filters；group_by 取 None / platform_code / question_id。"""
    refs = ref_stats(f.start, f.end)
    quad = quadrant_case(refs.c.own_cited, refs.c.own, AE.mention_position).label("quadrant")
    key = {None: None, "platform_code": AE.platform_code, "question_id": AE.question_id}[group_by]
    cols = [quad, func.count().label("n")] + ([key.label("k")] if key is not None else [])
    q = (
        select(*cols)
        .select_from(answer_effective)
        .join(Question, Question.id == AE.question_id)
        .outerjoin(refs, (refs.c.answer_id == AE.id) & (refs.c.run_date == AE.run_date))
        .where(AE.brand_id == f.brand_id, AE.run_date.between(f.start, f.end), Question.tier.in_(f.tiers))
    )
    if f.platforms:
        q = q.where(AE.platform_code.in_(f.platforms))
    q = q.group_by(quad, *([key] if key is not None else []))
    out: dict[str | int | None, dict[str, int]] = {}
    for row in s.execute(q).mappings():
        bucket = out.setdefault(row["k"] if key is not None else None, dict.fromkeys(QUADRANTS, 0))
        bucket[row["quadrant"]] = row["n"]
    return out


# ---- E-02 / E-03 检索词 ---------------------------------------------------------

_KEYWORD_ROWS = """
SELECT lower(btrim(k)) AS keyword, ra.id AS answer_id, ra.run_date, ra.platform_code, ra.question_id,
       EXISTS (SELECT 1 FROM answer_reference ar
               WHERE ar.answer_id = ra.id AND ar.run_date = ra.run_date AND ar.owner_type = 'own') AS has_own
FROM raw_answer ra
JOIN question q ON q.id = ra.question_id
CROSS JOIN LATERAL unnest(ra.search_keywords) AS k
WHERE ra.brand_id = :brand_id AND ra.run_date BETWEEN :start AND :end AND q.tier = ANY(:tiers)
  AND btrim(k) <> '' {platform_filter}
"""


def keyword_rows(s: Session, f) -> list:
    """检索词明细行：每条回答的每个改写检索词一行。量级是 回答数 × 4 左右，直接在内存里聚合。"""
    sql = _KEYWORD_ROWS.format(platform_filter="AND ra.platform_code = ANY(:platforms)" if f.platforms else "")
    params = {"brand_id": f.brand_id, "start": f.start, "end": f.end, "tiers": list(f.tiers)}
    if f.platforms:
        params["platforms"] = list(f.platforms)
    return s.execute(text(sql), params).all()


# ---- E-11 作品引用追踪 -----------------------------------------------------------


def article_reference_rows(
    s: Session, brand_id: int, start: date | None, end: date | None, tiers, *, article_url_id: int | None = None
) -> list:
    """登记文章被搜到 / 被引用的明细：(article_url_id, answer_id, run_date, platform, question, is_cited, mentioned)。

    按规范化 URL 对上信源（《数据库设计》§7）；start / end 为 None 时查全部历史（算「首次」时间点用）。
    """
    conds = [ArticleUrl.brand_id == brand_id, AE.brand_id == brand_id, Question.tier.in_(tiers)]
    if article_url_id is not None:
        conds.append(ArticleUrl.id == article_url_id)
    ref_join = (AnswerReference.workspace_id == ArticleUrl.workspace_id) & (
        AnswerReference.url_normalized == ArticleUrl.url_normalized
    )
    if start is not None and end is not None:
        ref_join = ref_join & AnswerReference.run_date.between(start, end)
    q = (
        select(
            ArticleUrl.id.label("article_url_id"), AE.id.label("answer_id"), AE.run_date, AE.platform_code,
            AE.question_id, AnswerReference.is_cited, AE.mention_position.is_not(None).label("mentioned"),
        )
        .select_from(ArticleUrl)
        .join(AnswerReference, ref_join)
        .join(answer_effective, (AE.id == AnswerReference.answer_id) & (AE.run_date == AnswerReference.run_date))
        .join(Question, Question.id == AE.question_id)
        .where(*conds)
    )  # fmt: skip
    return s.execute(q).all()


# ---- E-04 信源平台权重表 -----------------------------------------------------------


def platform_weights(s: Session, f, by: str = "domain") -> list:
    """AI 平台 × 信源：出现次数（在信源列表里）与被引次数（is_cited）。

    §9.2「信源被引率」= 被引次数 / 出现次数。按有效回答的范围过滤，对照组不计入。
    by = "domain" 按信源域名分组（另带我的 / 竞品条数，用来判归属）；by = "owner_type" 按三色归属分组。
    返回 (分组键, platform_code, referenced, cited, own, competitor) 行，聚合在调用方做。
    """
    key = AnswerReference.domain if by == "domain" else func.coalesce(AnswerReference.owner_type, "third")
    q = (
        select(
            key.label("k"), AE.platform_code, func.count().label("referenced"),
            func.count().filter(AnswerReference.is_cited).label("cited"),
            func.count().filter(AnswerReference.owner_type == "own").label("own"),
            func.count().filter(AnswerReference.owner_type == "competitor").label("competitor"),
        )
        .select_from(AnswerReference)
        .join(answer_effective, (AE.id == AnswerReference.answer_id) & (AE.run_date == AnswerReference.run_date))
        .join(Question, Question.id == AE.question_id)
        .where(AnswerReference.run_date.between(f.start, f.end), AE.brand_id == f.brand_id,
               AE.run_date.between(f.start, f.end), Question.tier.in_(f.tiers))
        .group_by(key, AE.platform_code)
    )  # fmt: skip
    if f.platforms:
        q = q.where(AE.platform_code.in_(f.platforms))
    return s.execute(q).all()
