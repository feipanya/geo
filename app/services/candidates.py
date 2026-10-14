"""推荐追问回流候选池（B-20，《管理端功能设计》§3.3）。

平台给出的推荐追问是真实用户路径，比大模型编的问题准。入库时顺手回流：同一品牌下同一问法只留一行，
累计出现次数、记下出现过的平台；已经在正式问题库里的问法不进候选池。人工采纳后才转为正式问题。

历史数据可随时从 raw_answer 重算（backfill），候选池只是它的聚合视图（《功能需求清单》§K 原则 2）。
"""

from collections import defaultdict
from datetime import datetime

from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.timeutil import utcnow
from app.db.models import Question, QuestionCandidate, RawAnswer

MAX_LEN = 300


def normalize(text: str) -> str:
    """去首尾空白、合并连续空白（含全角空格），过长截断。回流与回填用同一个函数，去重才可靠。"""
    return " ".join(text.split())[:MAX_LEN]


def existing_questions(s: Session, brand_id: int, texts: set[str]) -> set[str]:
    if not texts:
        return set()
    rows = s.scalars(
        select(Question.text).where(
            Question.brand_id == brand_id, Question.deleted_at.is_(None), Question.text.in_(sorted(texts))
        )
    )
    return texts & {normalize(t) for t in rows}


def record(s: Session, workspace_id: int, brand_id: int, platform_code: str, questions: list[str] | None) -> int:
    """入库事务里调用：把一条回答的推荐追问计入候选池。返回计入的条数。"""
    texts = {normalize(q) for q in questions or () if q and q.strip()}
    texts -= existing_questions(s, brand_id, texts)
    now = utcnow()
    for text in sorted(texts):
        stmt = insert(QuestionCandidate).values(
            workspace_id=workspace_id, brand_id=brand_id, text=text, source_platform=platform_code,
            platforms=[platform_code], occurrence_count=1, first_seen_at=now, last_seen_at=now,
        )  # fmt: skip
        s.execute(
            stmt.on_conflict_do_update(
                index_elements=["brand_id", "text"],
                set_={
                    "occurrence_count": QuestionCandidate.occurrence_count + 1,
                    "last_seen_at": now,
                    "platforms": case(
                        (QuestionCandidate.platforms.any(platform_code), QuestionCandidate.platforms),
                        else_=func.array_append(QuestionCandidate.platforms, platform_code),
                    ),
                },
            )
        )
    return len(texts)


def backfill(s: Session, brand_id: int) -> int:
    """按 raw_answer 全部历史重算该品牌的候选池计数与平台（采纳 / 拒绝的状态保留）。返回候选数。"""
    agg: dict[str, dict] = defaultdict(lambda: {"count": 0, "platforms": [], "first": None, "last": None})
    workspace_id = None
    rows = s.execute(
        select(RawAnswer.workspace_id, RawAnswer.platform_code, RawAnswer.recommended_questions, RawAnswer.created_at)
        .where(RawAnswer.brand_id == brand_id, RawAnswer.recommended_questions.is_not(None))
        .order_by(RawAnswer.created_at)
    )
    for ws, platform, questions, created_at in rows:
        workspace_id = ws
        for text in {normalize(q) for q in questions if q and q.strip()}:
            a = agg[text]
            a["count"] += 1
            if platform not in a["platforms"]:
                a["platforms"].append(platform)
            a["first"] = a["first"] or created_at
            a["last"] = created_at
    for text in existing_questions(s, brand_id, set(agg)):
        agg.pop(text)
    for text, a in agg.items():
        first: datetime = a["first"]
        stmt = insert(QuestionCandidate).values(
            workspace_id=workspace_id, brand_id=brand_id, text=text, source_platform=a["platforms"][0],
            platforms=a["platforms"], occurrence_count=a["count"], first_seen_at=first, last_seen_at=a["last"],
        )  # fmt: skip
        s.execute(
            stmt.on_conflict_do_update(
                index_elements=["brand_id", "text"],
                set_={
                    "occurrence_count": a["count"],
                    "platforms": a["platforms"],
                    "first_seen_at": first,
                    "last_seen_at": a["last"],
                },  # fmt: skip
            )
        )
    return len(agg)
