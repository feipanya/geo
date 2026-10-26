"""入队（B-05 – B-08、C-04）：计划任务只入队、绝不执行（《部署与运维方案》§8）。

1. 数据库咨询锁防重入（flock 之外的第二道防线）：同一 tier、同一天只有一个入队进程
2. 找出今天到期的 (品牌, tier) 配置；客户须为 trial / active，暂停与终止的不跑
3. 确定性切批，写 provider_task + provider_subtask；consumer_task_id 唯一约束兜底，
   重复入队不会产生重复提交（B-07）
4. 配额闸（C-04）按 workspace.quota_action 处理：alert 照跑并告警、downgrade 只跑核心层
   与对照组、stop 不跑；用量达 80% 先预警
返回新建的 provider_task id，由调用方投递提交任务。
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.money import to_amount
from app.core.timeutil import month_start
from app.db.models import (
    Brand,
    MonitorConfig,
    ProviderSubtask,
    ProviderTask,
    Question,
    Workspace,
)
from app.db.session import system_session
from app.providers import get_provider
from app.services import alerts, cost
from app.services.monitoring import batching, rules

ACTIVE_WORKSPACE = ("trial", "active")
DOWNGRADE_KEEPS = ("core", "control")
IN_FLIGHT = ("pending", "submitted", "processing")


@dataclass
class EnqueueResult:
    created_task_ids: list[int] = field(default_factory=list)
    skipped_existing: int = 0
    skipped_by_quota: list[str] = field(default_factory=list)  # "ws-brand-tier"
    locked_out: bool = False


def _month_committed_calls(s: Session, workspace_id: int, run_date: date) -> int:
    """本月已入库的检测次数 + 本月在途子任务数。"""
    used = cost.month_calls_used(s, workspace_id, run_date)
    in_flight = s.scalar(
        select(func.coalesce(func.sum(ProviderTask.subtask_count), 0)).where(
            ProviderTask.workspace_id == workspace_id,
            ProviderTask.run_date >= month_start(run_date),
            ProviderTask.status.in_(IN_FLIGHT),
        )
    )
    return used + int(in_flight or 0)


def _quota_allows(s: Session, workspace_id: int, tier: str, new_calls: int, run_date: date) -> bool:
    limit, action = cost.workspace_quota(s, workspace_id)
    if limit is None:
        return True
    committed = _month_committed_calls(s, workspace_id, run_date)
    after = committed + new_calls
    if after <= limit:
        if after >= limit * 0.8:
            alerts.raise_alert(
                "quota_reached", alerts.Level.MEDIUM, f"客户 {workspace_id} 本月配额已用 80%",
                f"已用/在途 {committed}，本次 +{new_calls}，上限 {limit}", workspace_id=workspace_id,
            )  # fmt: skip
        return True
    allowed = action == "alert" or (action == "downgrade" and tier in DOWNGRADE_KEEPS)
    alerts.raise_alert(
        "quota_reached", alerts.Level.HIGH, f"客户 {workspace_id} 本月配额触顶（{action}）",
        f"已用/在途 {committed}，本次 +{new_calls}，上限 {limit}；{tier} 层{'照常执行' if allowed else '本次不执行'}",
        workspace_id=workspace_id,
    )  # fmt: skip
    return allowed


def _next_manual_seq(s: Session, brand_id: int, tier: str, run_date: date) -> int:
    pattern = f"%-{run_date:%Y%m%d}-{tier}-%-m%"
    ids = s.scalars(
        select(ProviderTask.consumer_task_id).where(
            ProviderTask.brand_id == brand_id, ProviderTask.consumer_task_id.like(pattern)
        )
    ).all()
    seqs = [int(c.rsplit("-m", 1)[1]) for c in ids if c.rsplit("-m", 1)[1].isdigit()]
    return max(seqs, default=0) + 1


def enqueue(
    tier: str,
    run_date: date,
    *,
    manual: bool = False,
    workspace_id: int | None = None,
    brand_id: int | None = None,
) -> EnqueueResult:
    """manual=True：手动补跑，不看频率是否到期，consumer_task_id 追加 -m{n}。"""
    if tier not in rules.TIERS:
        raise ValueError(f"未知的 tier：{tier}")
    provider = get_provider()
    result = EnqueueResult()
    with system_session() as s, s.begin():
        if not manual:
            got = s.execute(
                text("SELECT pg_try_advisory_xact_lock(hashtext(:k))"), {"k": f"enqueue:{tier}:{run_date}"}
            ).scalar()
            if not got:
                result.locked_out = True
                return result
        q = (
            select(MonitorConfig, Brand.name)
            .join(Brand, Brand.id == MonitorConfig.brand_id)
            .join(Workspace, Workspace.id == MonitorConfig.workspace_id)
            .where(
                MonitorConfig.tier == tier,
                MonitorConfig.is_active,
                Brand.is_active,
                Brand.deleted_at.is_(None),
                Workspace.status.in_(ACTIVE_WORKSPACE),
                Workspace.deleted_at.is_(None),
            )
        )
        if workspace_id is not None:
            q = q.where(MonitorConfig.workspace_id == workspace_id)
        if brand_id is not None:
            q = q.where(MonitorConfig.brand_id == brand_id)
        supports = cost.platform_reasoning_support(s)
        book = cost.load_price_book(s, provider.name)

        for cfg, _brand_name in s.execute(q).all():
            if not manual and not rules.is_due(cfg.frequency_type, cfg.frequency_detail, run_date):
                continue
            questions = [
                batching.QuestionInput(qq.id, qq.text, qq.use_reasoning, qq.region_code)
                for qq in s.scalars(
                    select(Question).where(
                        Question.brand_id == cfg.brand_id,
                        Question.tier == tier,
                        Question.is_active,
                        Question.deleted_at.is_(None),
                    )
                )
            ]
            if not questions:
                continue
            platforms = rules.expand_platforms(cfg.platform_codes, cfg.dual_device)
            planned = batching.plan_batches(questions, platforms, cfg.mode, supports)
            new_calls = sum(b.subtask_count for b in planned)
            if not _quota_allows(s, cfg.workspace_id, tier, new_calls, run_date):
                result.skipped_by_quota.append(f"{cfg.workspace_id}-{cfg.brand_id}-{tier}")
                continue
            manual_seq = _next_manual_seq(s, cfg.brand_id, tier, run_date) if manual else None
            for b in planned:
                estimated = to_amount(
                    sum((book.unit_price(p, b.mode) for p in b.platform_codes), Decimal(0)) * len(b.question_ids)
                )
                row = s.execute(
                    insert(ProviderTask)
                    .values(
                        workspace_id=cfg.workspace_id,
                        brand_id=cfg.brand_id,
                        provider=provider.name,
                        consumer_task_id=batching.consumer_task_id(
                            cfg.workspace_id, cfg.brand_id, run_date, tier, b.batch_seq, manual_seq
                        ),
                        run_date=run_date,
                        tier=tier,
                        batch_seq=b.batch_seq,
                        status="pending",
                        question_count=len(b.question_ids),
                        platform_count=len(b.platform_codes),
                        subtask_count=b.subtask_count,
                        estimated_cost=estimated,
                    )  # fmt: skip
                    .on_conflict_do_nothing(index_elements=["provider", "consumer_task_id"])
                    .returning(ProviderTask.id)
                ).scalar()
                if row is None:
                    result.skipped_existing += 1
                    continue
                s.add_all(
                    ProviderSubtask(
                        workspace_id=cfg.workspace_id,
                        provider_task_id=row,
                        question_id=qid,
                        platform_code=p,
                        mode=b.mode,
                        status="pending",
                    )  # fmt: skip
                    for qid in b.question_ids
                    for p in b.platform_codes
                )
                result.created_task_ids.append(row)
    return result


def tasks_by_brand(task_ids: list[int]) -> dict[int, list[int]]:
    """给调用方汇报用：brand_id → 新建任务 id。"""
    out: dict[int, list[int]] = defaultdict(list)
    if not task_ids:
        return out
    with system_session() as s:
        for tid, bid in s.execute(select(ProviderTask.id, ProviderTask.brand_id).where(ProviderTask.id.in_(task_ids))):
            out[bid].append(tid)
    return out
