"""确定性切批与 consumer_task_id（B-06、B-07，《数据库设计》§4 provider_task 生成规则）。

切批规则：每道题按平台算出实际模式，把「同模式、同地域、同平台集合」的题归为一组，
组内按 question_id 升序每 50 题一批，组按 (模式, 地域, 平台集合) 排序后顺序编号。
同一天重复入队，切出的批次与序号完全一致——幂等的前提。
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from app.providers.base import MAX_QUESTIONS_PER_BATCH
from app.services.monitoring import rules


@dataclass(frozen=True)
class QuestionInput:
    id: int
    text: str
    use_reasoning: bool
    region_code: str | None


@dataclass(frozen=True)
class PlannedBatch:
    batch_seq: int
    mode: str
    region_code: str | None
    platform_codes: tuple[str, ...]
    question_ids: tuple[int, ...]

    @property
    def subtask_count(self) -> int:
        return len(self.platform_codes) * len(self.question_ids)


def consumer_task_id(
    workspace_id: int, brand_id: int, run_date: date, tier: str, batch_seq: int, manual_seq: int | None = None
) -> str:
    base = f"{workspace_id}-{brand_id}-{run_date:%Y%m%d}-{tier}-{batch_seq}"
    return f"{base}-m{manual_seq}" if manual_seq else base


def plan_batches(
    questions: list[QuestionInput],
    platform_codes: list[str],
    tier_mode: str,
    supports_reasoning: dict[str, bool],
) -> list[PlannedBatch]:
    groups: dict[tuple[str, str, tuple[str, ...]], list[int]] = defaultdict(list)
    for q in sorted(questions, key=lambda q: q.id):
        by_mode: dict[str, list[str]] = defaultdict(list)
        for p in platform_codes:
            mode = rules.effective_mode(
                use_reasoning=q.use_reasoning,
                tier_mode=tier_mode,
                platform_supports_reasoning=supports_reasoning.get(p, True),
            )
            by_mode[mode].append(p)
        for mode, platforms in by_mode.items():
            groups[(mode, q.region_code or "", tuple(sorted(platforms)))].append(q.id)

    batches, seq = [], 0
    for (mode, region, platforms), ids in sorted(groups.items()):
        for start in range(0, len(ids), MAX_QUESTIONS_PER_BATCH):
            seq += 1
            batches.append(
                PlannedBatch(seq, mode, region or None, platforms, tuple(ids[start : start + MAX_QUESTIONS_PER_BATCH]))
            )
    return batches
