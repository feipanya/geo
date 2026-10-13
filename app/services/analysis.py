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

from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import Session

from app.db.models import AnswerReference, Brand, BrandAlias, Competitor, CompetitorAlias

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
