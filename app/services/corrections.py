"""人工校正的随机抽检队列（E-14）：品牌页的队列与 owner 的跨客户队列共用同一个抽样口径。

从近 N 天还没人看过的回答里随机抽（对照组不抽：它不进客户指标）。校正本身仍走品牌下的端点，
按客户作用域写入，校正值经 answer_effective 立即回流全部指标。
"""

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import Brand, Correction, Question, RawAnswer, Workspace
from app.db.session import system_session
from app.services import analysis
from app.services.overview import OVERVIEW_STATUSES


def unreviewed(end: date, days: int, *, brand_id: int | None = None, platforms: list[str] | None = None):
    start = end - timedelta(days=days - 1)
    reviewed = select(Correction.answer_id).where(Correction.run_date >= start)
    q = (
        select(RawAnswer, Question.text)
        .join(Question, Question.id == RawAnswer.question_id)
        .where(RawAnswer.run_date.between(start, end), RawAnswer.id.not_in(reviewed), Question.tier != "control")
    )
    if brand_id is not None:
        q = q.where(RawAnswer.brand_id == brand_id)
    if platforms:
        q = q.where(RawAnswer.platform_code.in_(platforms))
    return q


def sample(s: Session, q, size: int) -> tuple[int, list[tuple[RawAnswer, str]]]:
    total = s.scalar(select(func.count()).select_from(q.subquery())) or 0
    return total, list(s.execute(q.order_by(func.random()).limit(size)).tuples())


@dataclass
class CrossItem:
    answer: RawAnswer
    question: str
    workspace_name: str
    brand_name: str
    own_terms: list[str]
    competitor_terms: list[str]


def cross_client(end: date, days: int, size: int, platforms: list[str] | None = None) -> tuple[int, list[CrossItem]]:
    """跨客户随机抽检（owner）：只抽试用 / 正式 / 暂停中的客户，已终止与归档的不再花人力。"""
    active = select(Workspace.id).where(Workspace.status.in_(OVERVIEW_STATUSES), Workspace.deleted_at.is_(None))
    q = unreviewed(end, days, platforms=platforms).where(RawAnswer.workspace_id.in_(active))
    with system_session() as s:
        total, rows = sample(s, q, size)
        names = dict(s.execute(select(Workspace.id, Workspace.name)).all())
        brand_ids = {ra.brand_id for ra, _ in rows}
        brands = dict(s.execute(select(Brand.id, Brand.name).where(Brand.id.in_(brand_ids))).all())
        terms = {bid: analysis.brand_terms(s, bid) for bid in brands}
        s.expunge_all()
    return total, [
        CrossItem(ra, text, names.get(ra.workspace_id, ""), brands.get(ra.brand_id, ""), *terms[ra.brand_id])
        for ra, text in rows
    ]
