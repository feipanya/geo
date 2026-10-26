"""Claude 适配器：官方 SDK（anthropic），一律非流式（《开发执行方案》§2 跨境：流式长连接容易半截中断）。

- 不发 thinking 参数：当前的 Opus / Sonnet / Haiku 默认就是自适应思考，深浅由路由 options 里的 effort 控制
- 不发 temperature：当前模型拒绝非默认的采样参数（400），路由里的 temperature 只对兼容接口生效
- 结构化输出走 output_config.format；SDK 内部不重试（max_retries=0），重试与降级统一在网关里做
- Opus / Sonnet 带服务端拒答兜底 fallbacks="default"（beta server-side-fallback-2026-07-01）；
  Haiku 没有服务端兜底，不带。整条链仍拒答时 stop_reason = refusal，按本次调用失败处理
- 联网搜索（路由 options.web_search.max_uses，方向分析用）：带服务端工具 web_search_20260209。联网结果带引用，
  与结构化输出不能同时用，此时不发 output_config.format，由 prompt 约束输出、网关本地校验。
  服务端工具循环到上限返回 pause_turn 时，把已有内容原样回传继续（不加「继续」之类的用户消息），最多续 3 次
"""

from typing import Any

import anthropic

from app.llm.base import LLMError, LLMRefusal, LLMRequest, LLMResponse, LLMServerError, LLMTimeout

WEB_SEARCH_TOOL = "web_search_20260209"
MAX_CONTINUATIONS = 3
SERVER_FALLBACK_MODELS = frozenset({"claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"})
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class ClaudeAdapter:
    def __init__(self, api_key: str, timeout: float, http_client: Any = None) -> None:
        kwargs: dict[str, Any] = {"api_key": api_key, "timeout": timeout, "max_retries": 0}
        if http_client is not None:  # 测试注入假的传输层，不发真实请求
            kwargs["http_client"] = http_client
        self.client = anthropic.Anthropic(**kwargs)

    def complete(self, req: LLMRequest) -> LLMResponse:
        messages: list[Any] = list(req.messages)
        params: dict[str, Any] = {"model": req.model, "max_tokens": req.max_tokens}
        if req.system:
            params["system"] = req.system
        web_search = req.options.get("web_search")
        output_config: dict[str, Any] = {}
        if req.options.get("effort"):
            output_config["effort"] = req.options["effort"]
        if web_search:
            params["tools"] = [{"type": WEB_SEARCH_TOOL, "name": "web_search",
                                "max_uses": int(web_search.get("max_uses") or 5)}]  # fmt: skip
        elif req.json_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": req.json_schema}
        if output_config:
            params["output_config"] = output_config
        texts: list[str] = []
        usage = [0, 0]
        searches = 0
        for _ in range(MAX_CONTINUATIONS + 1):
            resp = self._create(req.model, {**params, "messages": messages})
            usage[0] += resp.usage.input_tokens or 0
            usage[1] += resp.usage.output_tokens or 0
            server_use = getattr(resp.usage, "server_tool_use", None)
            searches += int(getattr(server_use, "web_search_requests", 0) or 0)
            texts.extend(b.text for b in resp.content if getattr(b, "type", None) == "text")
            if resp.stop_reason != "pause_turn":
                break
            messages = [*list(req.messages), {"role": "assistant", "content": resp.content}]
        total = (usage[0], usage[1])
        if resp.stop_reason == "refusal":
            category = getattr(getattr(resp, "stop_details", None), "category", None)
            raise LLMRefusal(f"Claude 拒答（{category or '未注明类别'}）", usage=total)
        if resp.stop_reason == "max_tokens":
            err = LLMError(f"输出被 max_tokens（{req.max_tokens}）截断，调大路由的 max_tokens")
            err.usage = total
            raise err
        if resp.stop_reason == "pause_turn":
            err = LLMServerError(f"联网搜索续写 {MAX_CONTINUATIONS} 次仍未完成")
            err.usage = total
            raise err
        return LLMResponse(text="".join(texts), model=resp.model, input_tokens=total[0], output_tokens=total[1],
                           stop_reason=resp.stop_reason,
                           tool_calls={"web_search": searches} if searches else {})  # fmt: skip

    def _create(self, model: str, params: dict[str, Any]) -> Any:
        try:
            if model in SERVER_FALLBACK_MODELS:
                return self.client.beta.messages.create(**params, betas=[FALLBACK_BETA], fallbacks="default")
            return self.client.messages.create(**params)
        except anthropic.APITimeoutError as exc:
            raise LLMTimeout(f"Claude 超时：{exc}") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMServerError(f"Claude 连接失败：{exc}") from exc
        except anthropic.RateLimitError as exc:
            raise LLMServerError(f"Claude 限流：{exc.message}") from exc
        except anthropic.APIStatusError as exc:
            err = LLMServerError if exc.status_code >= 500 else LLMError
            raise err(f"Claude 返回 {exc.status_code}：{exc.message}") from exc
