"""MockProvider（B-03）：开发与 CI 全程零成本。

- 无状态：provider_task_id 里带提交时间，结果按「问题 × 平台 × 日期」的稳定哈希生成，
  API、Worker、CLI 分属不同进程也能看到同一份结果
- 故障注入：测试里按 consumer_task_id 前缀登记场景（提交报错、超时但已受理、
  一直 processing、部分平台失败、余额），用来证明 M1 验收门槛里的各种异常路径
- 能力缺失模式（B-04）：set_missing_fields() 或环境变量 MOCK_MISSING_FIELDS（逗号分隔）声明
  不提供的判定字段，capabilities() 随之变化、这些字段恒为 None，模拟自建采集器
- 这里的数据结构是内部结构，不模仿任何供应商的响应格式；真实响应的回放在
  拿到录制样本后由 molizhishu 适配器的测试负责
"""

import os
import threading
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from app.core.timeutil import utcnow
from app.providers.base import (
    BatchItem,
    FailedSubtask,
    FetchResult,
    MonitorBatch,
    NormalizedAnswer,
    NormalizedBrandRanking,
    NormalizedKeywordEval,
    NormalizedReference,
    NormalizedVideo,
    ProviderCapabilities,
    ProviderError,
    ProviderTaskRef,
    ProviderTimeout,
    ReconciliationSummary,
    TaskState,
    TaskStatus,
    stable_hash,
)

MOCK_PRICES = {"search": Decimal("0.0900"), "reasoning_search": Decimal("0.1800")}
# 1×1 透明 PNG
_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
)
_REFERENCE_POOL = (
    "https://zhuanlan.zhihu.com/p/{n}?utm_source=wechat&utm_medium=social",
    "http://mp.weixin.qq.com/s?__biz=MzA{n}&mid={n}&idx=1&sn=ab{n}&chksm=ff{n}&scene=21#wechat_redirect",
    "https://www.bilibili.com/video/BV1{n}?spm_id_from=333.337&vd_source=x{n}",
    "https://baijiahao.baidu.com/s?id={n}&wfr=spider&for=pc",
    "https://WWW.Example-Brand.com:443/news/{n}/?utm_campaign=geo",
    "https://www.xiaohongshu.com/explore/{n}?xsec_token=t{n}",
)
_COMPETITORS = ("竞品甲", "竞品乙", "竞品丙")


@dataclass
class MockScenario:
    submit_errors: list[ProviderError] = field(default_factory=list)  # 依次抛出
    timeout_but_accepted: bool = False  # 抛超时，但"供应商侧"其实已受理（B-13）
    poll_status: TaskStatus | None = None  # 强制轮询状态，如一直 processing
    fail_platforms: frozenset[str] = frozenset()  # 这些平台的子任务失败
    balance: Decimal | None = None


_lock = threading.Lock()
_scenarios: dict[str, MockScenario] = {}
_accepted: dict[str, ProviderTaskRef] = {}  # 仅用于"超时但已受理"场景（进程内）
_billed: dict[str, tuple[date, Decimal]] = {}  # 进程内账单，按子任务计一次（重复拉取不重复扣费），供对账测试
_OPTIONAL = frozenset({"mention_position", "mention_context", "sentiment", "brand_rankings", "keyword_evals"})


def _env_missing() -> frozenset[str]:
    names = {n.strip() for n in os.environ.get("MOCK_MISSING_FIELDS", "").split(",") if n.strip()}
    if unknown := names - _OPTIONAL:
        raise ValueError(f"MOCK_MISSING_FIELDS 只能是 {sorted(_OPTIONAL)}，收到 {sorted(unknown)}")
    return frozenset(names)


_missing: frozenset[str] = _env_missing()


def set_missing_fields(fields: frozenset[str] | set[str]) -> None:
    global _missing
    if unknown := set(fields) - _OPTIONAL:
        raise ValueError(f"不支持模拟缺失：{sorted(unknown)}")
    _missing = frozenset(fields)


def register_scenario(consumer_task_id_prefix: str, scenario: MockScenario) -> None:
    with _lock:
        _scenarios[consumer_task_id_prefix] = scenario


def reset() -> None:
    global _missing
    with _lock:
        _scenarios.clear()
        _accepted.clear()
        _billed.clear()
    _missing = _env_missing()


def _scenario(consumer_task_id: str) -> MockScenario | None:
    with _lock:
        for prefix in sorted(_scenarios, key=len, reverse=True):
            if consumer_task_id.startswith(prefix):
                return _scenarios[prefix]
    return None


class MockProvider:
    name = "mock"
    version = "mock-1"

    def __init__(self) -> None:
        self.complete_after = int(os.environ.get("MOCK_COMPLETE_AFTER_SECONDS", "0"))

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            answer_fields=frozenset(NormalizedAnswer.__dataclass_fields__) - _missing,
            lookup_by_consumer_task_id=True,
            callback=True,
            balance=True,
            reconciliation=True,
        )

    # ---- 提交 / 查询 ---------------------------------------------------------

    def submit(self, batch: MonitorBatch) -> ProviderTaskRef:
        scenario = _scenario(batch.consumer_task_id)
        ref = ProviderTaskRef(
            provider_task_id=f"mock-{int(utcnow().timestamp())}-{batch.consumer_task_id}",
            consumer_task_id=batch.consumer_task_id,
        )
        if scenario and scenario.submit_errors:
            raise scenario.submit_errors.pop(0)
        if scenario and scenario.timeout_but_accepted:
            scenario.timeout_but_accepted = False
            with _lock:
                _accepted[batch.consumer_task_id] = ref
            raise ProviderTimeout("模拟跨境超时（请求其实已被受理）")
        with _lock:
            _accepted[batch.consumer_task_id] = ref
        return ref

    def find_by_consumer_task_id(self, consumer_task_id: str) -> ProviderTaskRef | None:
        with _lock:
            return _accepted.get(consumer_task_id)

    def poll(self, ref: ProviderTaskRef) -> TaskState:
        scenario = _scenario(ref.consumer_task_id)
        if scenario and scenario.poll_status:
            return TaskState(status=scenario.poll_status)
        submitted = int(ref.provider_task_id.split("-")[1])
        if utcnow().timestamp() - submitted < self.complete_after:
            return TaskState(status=TaskStatus.PROCESSING)
        if scenario and scenario.fail_platforms:
            return TaskState(status=TaskStatus.PARTIAL_COMPLETED)
        return TaskState(status=TaskStatus.COMPLETED)

    def fetch(self, ref: ProviderTaskRef, batch: MonitorBatch) -> FetchResult:
        scenario = _scenario(ref.consumer_task_id)
        answers, failed = [], []
        for item in batch.items():
            subtask_ref = f"{ref.provider_task_id}:{item.question_id}:{item.platform_code}"
            if scenario and item.platform_code in scenario.fail_platforms:
                failed.append(FailedSubtask(subtask_ref, item.question_id, item.platform_code, "模拟子任务失败"))
                continue
            answer = self._answer(subtask_ref, item, batch)
            answers.append(replace(answer, **dict.fromkeys(_missing)) if _missing else answer)
        with _lock:
            _billed.update({a.provider_subtask_ref: (batch.run_date, a.cost or Decimal(0)) for a in answers})
        return FetchResult(answers=tuple(answers), failed=tuple(failed))

    def parse_callback(self, payload: dict[str, Any]) -> str | None:
        value = payload.get("taskId")
        return value if isinstance(value, str) and value.startswith("mock-") else None

    def screenshot_url_from_raw(self, raw: dict[str, Any]) -> str | None:
        value = raw.get("screenshot")
        return value if isinstance(value, str) else None

    def download_screenshot(self, url: str, *, max_bytes: int) -> tuple[bytes, str]:
        if not url.startswith("mock://"):
            raise ValueError(f"MockProvider 只认 mock:// 截图地址：{url}")
        if len(_PNG) > max_bytes:
            raise ValueError("截图超过大小上限")
        return _PNG, "image/png"

    def get_balance(self) -> Decimal | None:
        with _lock:
            for scenario in _scenarios.values():
                if scenario.balance is not None:
                    return scenario.balance
        return Decimal("10000.0000")

    def reconciliation_summary(self, stat_date: date) -> ReconciliationSummary | None:
        with _lock:
            amounts = [a for d, a in _billed.values() if d == stat_date]
        return ReconciliationSummary(stat_date=stat_date, count=len(amounts), amount=sum(amounts, Decimal(0)))

    # ---- 稳定的假结果 ---------------------------------------------------------

    def _answer(self, subtask_ref: str, item: BatchItem, batch: MonitorBatch) -> NormalizedAnswer:
        seed = stable_hash(item.question_id, item.platform_code, batch.run_date)
        mentioned = seed % 100 < 60
        position = (seed // 100) % 5 + 1 if mentioned else None
        sentiment = ("positive", "neutral", "negative")[(seed // 1000) % 3] if mentioned else None
        n = seed % 100000
        refs = tuple(
            NormalizedReference(
                url=tpl.format(n=n + i), is_cited=i < 3, index=i + 1, title=f"参考资料 {i + 1}", site=None
            )
            for i, tpl in enumerate(_REFERENCE_POOL)
        )
        rankings = [NormalizedBrandRanking(name, idx + 1) for idx, name in enumerate(_COMPETITORS)]
        if position is not None:
            rankings.insert(position - 1, NormalizedBrandRanking(batch.brand_name, position))
            rankings = [NormalizedBrandRanking(r.brand_name, i + 1) for i, r in enumerate(rankings)]
        keywords = (f"{item.question_text[:8]} 推荐", f"{item.question_text[:8]} 对比")
        evals = (
            (NormalizedKeywordEval("性价比高", "positive"), NormalizedKeywordEval("售后慢", "negative"))
            if mentioned
            else ()
        )
        return NormalizedAnswer(
            provider=self.name,
            provider_version=self.version,
            provider_subtask_ref=subtask_ref,
            question_id=item.question_id,
            platform_code=item.platform_code,
            mode=item.mode,
            region_code=batch.region_code,
            answer_text=f"关于「{item.question_text}」：" + (f"推荐 {batch.brand_name}。" if mentioned else "略。"),
            reasoning_text="（模拟推理过程）" if item.mode == "reasoning_search" else None,
            search_keywords=keywords,
            recommended_questions=(f"{item.question_text}有哪些注意事项？",),
            mention_position=position,
            mention_context=f"……{batch.brand_name}……" if mentioned else None,
            sentiment=sentiment,
            category_ranking=None,
            references=refs,
            brand_rankings=tuple(rankings),
            keyword_evals=evals,
            videos=(NormalizedVideo(url=f"https://www.douyin.com/video/{n}", title="相关视频", position=1),),
            screenshot_url=f"mock://screenshot/{subtask_ref}.png" if batch.screenshot else None,
            share_url=f"https://share.example.com/{subtask_ref}",
            cost=MOCK_PRICES[item.mode],
            completed_at=datetime.now(UTC),
            raw={
                "mock": True,
                "subtask": subtask_ref,
                "seed": seed,
                "screenshot": f"mock://screenshot/{subtask_ref}.png" if batch.screenshot else None,
            },
        )
