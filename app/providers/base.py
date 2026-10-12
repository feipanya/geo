"""Provider 适配层的内部标准结构（《技术方案》§6 四条设计纪律）。

1. NormalizedAnswer 是内部结构，不是任何供应商的结构
2. capabilities() 声明能力差异；不支持的字段一律为 None（不是空列表、不是 neutral），
   下游据此判断"不支持"与"没有"，并用本地 LLM 补算（B-04）
3. provider / provider_version 落在每条 raw_answer 上，换源时趋势图能标注断层
4. 成本预估统一由 services/cost 基于 price_table 计算，不由各 provider 各算一套
"""

import hashlib
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Protocol

MAX_QUESTIONS_PER_BATCH = 50
MAX_PLATFORMS_PER_BATCH = 50


class Mode(StrEnum):
    SEARCH = "search"
    REASONING_SEARCH = "reasoning_search"


# ---- 提交 -----------------------------------------------------------------


@dataclass(frozen=True)
class BatchQuestion:
    question_id: int
    text: str


@dataclass(frozen=True)
class BatchItem:
    """一个预期的子任务：问题 × 平台。"""

    question_id: int
    question_text: str
    platform_code: str
    mode: str


@dataclass(frozen=True)
class MonitorBatch:
    """一次提交。API 约束：问题 ≤ 50、平台 ≤ 50、地域单值、同一模式（B-06）。"""

    consumer_task_id: str
    workspace_id: int
    brand_id: int
    brand_name: str
    brand_aliases: tuple[str, ...]
    run_date: date
    mode: str
    region_code: str | None
    screenshot: int
    questions: tuple[BatchQuestion, ...]
    platform_codes: tuple[str, ...]
    callback_url: str | None = None

    def __post_init__(self) -> None:
        if not 1 <= len(self.questions) <= MAX_QUESTIONS_PER_BATCH:
            raise ValueError(f"每批问题数须在 1–{MAX_QUESTIONS_PER_BATCH} 之间：{len(self.questions)}")
        if not 1 <= len(self.platform_codes) <= MAX_PLATFORMS_PER_BATCH:
            raise ValueError(f"每批平台数须在 1–{MAX_PLATFORMS_PER_BATCH} 之间：{len(self.platform_codes)}")
        if self.mode not in Mode._value2member_map_:
            raise ValueError(f"不允许的监测模式：{self.mode}")

    def items(self) -> list[BatchItem]:
        return [BatchItem(q.question_id, q.text, p, self.mode) for q in self.questions for p in self.platform_codes]


@dataclass(frozen=True)
class ProviderTaskRef:
    provider_task_id: str
    consumer_task_id: str


# ---- 状态 -----------------------------------------------------------------


class TaskStatus(StrEnum):
    PROCESSING = "processing"
    COMPLETED = "completed"
    PARTIAL_COMPLETED = "partial_completed"
    FAILED = "failed"

    @property
    def is_final(self) -> bool:
        return self is not TaskStatus.PROCESSING


@dataclass(frozen=True)
class TaskState:
    status: TaskStatus
    done_count: int | None = None
    total_count: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)


# ---- 结果 -----------------------------------------------------------------


@dataclass(frozen=True)
class NormalizedReference:
    url: str
    is_cited: bool
    index: int | None = None
    title: str | None = None
    site: str | None = None
    summary: str | None = None
    publish_time: date | None = None
    icon: str | None = None


@dataclass(frozen=True)
class NormalizedBrandRanking:
    brand_name: str
    rank: int | None


@dataclass(frozen=True)
class NormalizedKeywordEval:
    keyword: str
    nature: str | None  # positive / negative / neutral
    context: str | None = None


@dataclass(frozen=True)
class NormalizedVideo:
    url: str | None
    title: str | None = None
    video_platform: str | None = None
    video_id: str | None = None
    cover: str | None = None
    author: str | None = None
    duration: str | None = None
    position: int | None = None


@dataclass(frozen=True)
class NormalizedAnswer:
    provider: str
    provider_version: str | None
    provider_subtask_ref: str
    question_id: int
    platform_code: str
    mode: str
    region_code: str | None
    answer_text: str | None
    reasoning_text: str | None
    search_keywords: tuple[str, ...] | None
    recommended_questions: tuple[str, ...] | None
    mention_position: int | None  # None = 未提及
    mention_context: str | None
    sentiment: str | None
    category_ranking: dict[str, Any] | None
    references: tuple[NormalizedReference, ...] | None  # reference ∪ citation，is_cited 区分
    brand_rankings: tuple[NormalizedBrandRanking, ...] | None
    keyword_evals: tuple[NormalizedKeywordEval, ...] | None
    videos: tuple[NormalizedVideo, ...] | None
    screenshot_url: str | None  # 供应商临时地址，转存 OSS 后不再使用
    share_url: str | None
    cost: Decimal | None
    completed_at: datetime | None
    raw: dict[str, Any]  # 原始响应，原样写入 raw_response


@dataclass(frozen=True)
class FailedSubtask:
    provider_subtask_ref: str | None
    question_id: int
    platform_code: str
    error: str


@dataclass(frozen=True)
class FetchResult:
    answers: tuple[NormalizedAnswer, ...]
    failed: tuple[FailedSubtask, ...] = ()


# ---- 能力与对账 -------------------------------------------------------------


@dataclass(frozen=True)
class ProviderCapabilities:
    # NormalizedAnswer 中可选字段里，该 provider 能提供的那些；其余恒为 None
    answer_fields: frozenset[str]
    lookup_by_consumer_task_id: bool  # 提交超时后能否按 consumerTaskId 查到任务（B-13）
    callback: bool
    balance: bool
    reconciliation: bool


@dataclass(frozen=True)
class ReconciliationSummary:
    stat_date: date
    count: int
    amount: Decimal


# ---- 错误分类（B-12） -------------------------------------------------------


class ProviderError(Exception):
    """retryable：同一 consumerTaskId 重试是否可能成功。"""

    retryable = False
    stop_all = False  # True = 停止该 provider 的全部提交（鉴权失效、余额不足）
    code = "provider_error"

    def __init__(self, message: str, *, provider_code: str | None = None) -> None:
        super().__init__(message)
        self.provider_code = provider_code


class ProviderParamError(ProviderError):
    """参数校验失败：是代码 bug，不重试，告警。"""

    code = "param_error"


class ProviderLimitError(ProviderError):
    """超出数量上限：是切批 bug，不重试，告警。"""

    code = "limit_exceeded"


class ProviderAuthError(ProviderError):
    stop_all = True
    code = "auth_failed"


class ProviderBalanceError(ProviderError):
    """余额不足：立即停止全部提交，critical 告警。"""

    stop_all = True
    code = "insufficient_balance"


class ProviderServerError(ProviderError):
    """供应商内部错误：指数退避重试。"""

    retryable = True
    code = "server_error"


class ProviderTimeout(ProviderError):
    """跨境超时 ≠ 失败：请求可能已在供应商侧成功。先查后重试（B-13）。"""

    retryable = True
    code = "timeout"


# ---- 协议 -----------------------------------------------------------------


class GeoProvider(Protocol):
    name: str
    version: str

    def capabilities(self) -> ProviderCapabilities: ...

    def submit(self, batch: MonitorBatch) -> ProviderTaskRef: ...

    def find_by_consumer_task_id(self, consumer_task_id: str) -> ProviderTaskRef | None:
        """仅当 capabilities().lookup_by_consumer_task_id 为真时调用。"""
        ...

    def poll(self, ref: ProviderTaskRef) -> TaskState: ...

    def fetch(self, ref: ProviderTaskRef, batch: MonitorBatch) -> FetchResult:
        """拉取已完成子任务的结果。batch 由调用方从库里重建，供无状态的实现使用。"""
        ...

    def parse_callback(self, payload: dict[str, Any]) -> str | None:
        """从回调请求体里取出 provider_task_id；认不出返回 None。"""
        ...

    def screenshot_url_from_raw(self, raw: dict[str, Any]) -> str | None:
        """从入库的 raw_response 里取回截图临时地址（转存是独立的可重试任务，只能从原始响应里找）。"""
        ...

    def download_screenshot(self, url: str, *, max_bytes: int) -> tuple[bytes, str]:
        """返回 (图片字节, content-type)。超过 max_bytes 抛 ValueError。"""
        ...

    def get_balance(self) -> Decimal | None: ...

    def reconciliation_summary(self, stat_date: date) -> ReconciliationSummary | None: ...


def stable_hash(*parts: object) -> int:
    """跨进程稳定的哈希（Python 内置 hash 每次启动都不同）。"""
    digest = hashlib.sha256("|".join(str(p) for p in parts).encode()).digest()
    return int.from_bytes(digest[:8], "big")
