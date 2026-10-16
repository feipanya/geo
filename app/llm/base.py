"""网关与各家适配器之间的内部结构。适配器只管「一次调用」，重试、降级、校验、记账都在网关里。"""

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class LLMRequest:
    model: str
    messages: tuple[dict[str, str], ...]  # [{"role": "user" | "assistant", "content": ...}]
    max_tokens: int
    system: str | None = None
    temperature: float | None = None
    options: dict[str, Any] = field(default_factory=dict)  # 路由里的模型专属参数，如 Claude 的 effort
    json_schema: dict[str, Any] | None = None  # 结构化输出；None = 自由文本（Markdown 等）
    meta: dict[str, Any] = field(default_factory=dict)  # task_type 等，只给 Mock 适配器生成确定性结果用


@dataclass(frozen=True)
class LLMResponse:
    text: str
    model: str  # 实际服务的模型（服务端兜底换了模型时与请求的不同）
    input_tokens: int
    output_tokens: int
    stop_reason: str | None = None
    tool_calls: dict[str, int] = field(default_factory=dict)  # 服务端工具的调用次数（按次计费），如 {"web_search": 3}


@dataclass(frozen=True)
class EmbedResponse:
    vectors: list[list[float]]  # 与输入顺序一致
    input_tokens: int


class LLMError(Exception):
    """retryable：同一模型再试一次可能成功（超时、限流、服务端错误、网络断开）。"""

    retryable = False
    code = "llm_error"
    usage: tuple[int, int] | None = None  # 已经产生的 token（拒答时也计费）


class LLMTimeout(LLMError):
    retryable = True
    code = "timeout"


class LLMServerError(LLMError):
    retryable = True
    code = "server_error"


class LLMRefusal(LLMError):
    """模型或安全分类器拒答（stop_reason = refusal）。换模型可能成功，同一模型重试没有意义。"""

    code = "refusal"

    def __init__(self, message: str, usage: tuple[int, int] | None = None) -> None:
        super().__init__(message)
        self.usage = usage


class LLMNotConfigured(LLMError):
    """路由、prompt 或密钥没配：不是故障，调用方据此降级（如运营中心只给规则建议）。"""

    code = "not_configured"


class LLMFailed(LLMError):
    """网关试完主模型与备用模型仍失败，或输出两次都不符合 Schema。业务表一律不写。"""

    code = "failed"
