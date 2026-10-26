"""各家适配器：Claude 走官方 SDK，国内模型走 OpenAI 兼容接口，开发与 CI 用 Mock。"""

from app.config import get_settings
from app.llm.base import LLMNotConfigured, LLMRequest, LLMResponse


class Adapter:  # 结构类型：complete(LLMRequest) -> LLMResponse
    def complete(self, req: LLMRequest) -> LLMResponse:  # pragma: no cover - 协议
        raise NotImplementedError


def get_adapter(provider: str) -> Adapter:
    """非生产默认 Mock（与检测数据源同样的思路，防止本地调试误花钱）；生产一律真实调用。"""
    settings = get_settings()
    if settings.effective_llm_backend == "mock":
        from app.llm.adapters.mock import MockLLM

        return MockLLM()
    if provider == "anthropic":
        if settings.anthropic_api_key is None:
            raise LLMNotConfigured("没有配置 ANTHROPIC_API_KEY")
        from app.llm.adapters.claude import ClaudeAdapter

        return ClaudeAdapter(settings.anthropic_api_key.get_secret_value(), settings.llm_timeout_seconds)
    endpoint = settings.llm_openai_compat.get(provider)
    if endpoint is None:
        raise LLMNotConfigured(f"路由用了 {provider}，但 LLM_OPENAI_COMPAT 里没有它的地址与密钥")
    from app.llm.adapters.openai_compat import OpenAICompatAdapter

    return OpenAICompatAdapter(endpoint.base_url, endpoint.api_key.get_secret_value(), settings.llm_timeout_seconds)
