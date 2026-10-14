"""Claude 适配器：官方 SDK（anthropic），一律非流式（《开发执行方案》§2 跨境：流式长连接容易半截中断）。

- 不发 thinking 参数：当前的 Opus / Sonnet / Haiku 默认就是自适应思考，深浅由路由 options 里的 effort 控制
- 不发 temperature：当前模型拒绝非默认的采样参数（400），路由里的 temperature 只对兼容接口生效
- 结构化输出走 output_config.format；SDK 内部不重试（max_retries=0），重试与降级统一在网关里做
- Opus / Sonnet 带服务端拒答兜底 fallbacks="default"（beta server-side-fallback-2026-07-01）；
  Haiku 没有服务端兜底，不带。整条链仍拒答时 stop_reason = refusal，按本次调用失败处理
"""

from typing import Any

import anthropic

from app.llm.base import LLMError, LLMRefusal, LLMRequest, LLMResponse, LLMServerError, LLMTimeout

SERVER_FALLBACK_MODELS = frozenset({"claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"})
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class ClaudeAdapter:
    def __init__(self, api_key: str, timeout: float, http_client: Any = None) -> None:
        kwargs: dict[str, Any] = {"api_key": api_key, "timeout": timeout, "max_retries": 0}
        if http_client is not None:  # 测试注入假的传输层，不发真实请求
            kwargs["http_client"] = http_client
        self.client = anthropic.Anthropic(**kwargs)

    def complete(self, req: LLMRequest) -> LLMResponse:
        params: dict[str, Any] = {"model": req.model, "max_tokens": req.max_tokens, "messages": list(req.messages)}
        if req.system:
            params["system"] = req.system
        output_config: dict[str, Any] = {}
        if req.options.get("effort"):
            output_config["effort"] = req.options["effort"]
        if req.json_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": req.json_schema}
        if output_config:
            params["output_config"] = output_config
        try:
            if req.model in SERVER_FALLBACK_MODELS:
                resp = self.client.beta.messages.create(**params, betas=[FALLBACK_BETA], fallbacks="default")
            else:
                resp = self.client.messages.create(**params)
        except anthropic.APITimeoutError as exc:
            raise LLMTimeout(f"Claude 超时：{exc}") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMServerError(f"Claude 连接失败：{exc}") from exc
        except anthropic.RateLimitError as exc:
            raise LLMServerError(f"Claude 限流：{exc.message}") from exc
        except anthropic.APIStatusError as exc:
            err = LLMServerError if exc.status_code >= 500 else LLMError
            raise err(f"Claude 返回 {exc.status_code}：{exc.message}") from exc
        usage = (resp.usage.input_tokens or 0, resp.usage.output_tokens or 0)
        if resp.stop_reason == "refusal":
            category = getattr(getattr(resp, "stop_details", None), "category", None)
            raise LLMRefusal(f"Claude 拒答（{category or '未注明类别'}）", usage=usage)
        text = "".join(b.text for b in resp.content if getattr(b, "type", None) == "text")
        if resp.stop_reason == "max_tokens":
            err = LLMError(f"输出被 max_tokens（{req.max_tokens}）截断，调大路由的 max_tokens")
            err.usage = usage
            raise err
        return LLMResponse(text=text, model=resp.model, input_tokens=usage[0], output_tokens=usage[1],
                           stop_reason=resp.stop_reason)  # fmt: skip
