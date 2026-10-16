"""大模型网关的纯逻辑：Prompt 解析与渲染、结构化 Schema、两个真实适配器的请求形状与错误分类（不发真实请求）。"""

import json

import httpx
import httpx2
import pytest

from app.llm import prompts
from app.llm.adapters.claude import FALLBACK_BETA, ClaudeAdapter
from app.llm.adapters.openai_compat import OpenAICompatAdapter
from app.llm.base import LLMError, LLMRefusal, LLMRequest, LLMServerError, LLMTimeout
from app.llm.schemas import structured_schema
from app.llm.schemas.attribution import AttributionOut, SuggestionsOut

TEMPLATE = """---
task: demo
version: v9
variables: a, b, c
required: a
truncate: c=5
---
第一行 {{a}}
可选 {{b}}
长文本 {{c}}
固定行
"""


def test_prompt_render_rules():
    p = prompts.parse(TEMPLATE)
    out = prompts.render(p, {"a": "甲", "b": "", "c": "1234567890"})
    assert "第一行 甲" in out and "可选" not in out  # 空变量整行省略
    assert "长文本 12345" in out and "以上为部分内容" in out  # 超长截断并注明
    with pytest.raises(prompts.PromptError, match="缺少必填变量：a"):
        prompts.render(p, {"a": " "})
    with pytest.raises(prompts.PromptError, match="未声明的变量"):
        prompts.parse(TEMPLATE.replace("固定行", "{{d}}"))


def test_baseline_prompts_parse():
    tasks = {prompts.parse(f.read_text()).task_type for f in prompts.baseline_files()}
    assert {"attribution", "suggestion", "answer_fill"} <= tasks


def test_structured_schema_fits_structured_output_limits():
    schema = structured_schema(SuggestionsOut)
    item = schema["$defs"]["SuggestionItem"]
    assert item["additionalProperties"] is False and set(item["required"]) == set(item["properties"])
    assert "maxLength" not in json.dumps(schema) and "default" not in json.dumps(schema)
    attr = structured_schema(AttributionOut)
    assert set(attr["required"]) == set(attr["properties"])  # 可空字段也列为必填，值用 null


def _claude(handler) -> ClaudeAdapter:
    import anthropic

    return ClaudeAdapter(
        "sk-test", 30, http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))
    )


def _message(text: str, stop: str = "end_turn", model: str = "claude-opus-5-5") -> dict:
    return {
        "id": "msg_1", "type": "message", "role": "assistant", "model": model, "stop_reason": stop,
        "stop_sequence": None, "usage": {"input_tokens": 120, "output_tokens": 30},
        "content": [{"type": "thinking", "thinking": "", "signature": "sig"}, {"type": "text", "text": text}],
    }  # fmt: skip


def test_claude_request_shape_for_opus_and_haiku():
    seen = []

    def handler(request):
        seen.append((request.url, dict(request.headers), json.loads(request.content)))
        return httpx2.Response(200, json=_message('{"ok": true}'))

    adapter = _claude(handler)
    req = LLMRequest(model="claude-opus-5-5", messages=({"role": "user", "content": "hi"},), max_tokens=16000,
                     temperature=0.3, options={"effort": "medium"}, json_schema={"type": "object"})  # fmt: skip
    resp = adapter.complete(req)
    assert resp.text == '{"ok": true}' and (resp.input_tokens, resp.output_tokens) == (120, 30)
    url, headers, body = seen[-1]
    assert FALLBACK_BETA in headers["anthropic-beta"] and body["fallbacks"] == "default"  # Opus 带服务端拒答兜底
    assert body["output_config"] == {
        "effort": "medium",
        "format": {"type": "json_schema", "schema": {"type": "object"}},
    }
    assert "temperature" not in body and "thinking" not in body  # 当前模型拒绝采样参数；思考默认自适应

    adapter.complete(LLMRequest(model="claude-haiku-5-5", messages=({"role": "user", "content": "hi"},), max_tokens=10))
    _, headers, body = seen[-1]
    assert "fallbacks" not in body and FALLBACK_BETA not in headers.get("anthropic-beta", "")  # Haiku 没有服务端兜底


@pytest.mark.parametrize(
    ("status", "body", "error", "retryable"),
    [
        (200, _message("", stop="refusal"), LLMRefusal, False),
        (200, _message('{"a"', stop="max_tokens"), LLMError, False),
        (529, {"type": "error", "error": {"type": "overloaded_error", "message": "busy"}}, LLMServerError, True),
        (429, {"type": "error", "error": {"type": "rate_limit_error", "message": "slow"}}, LLMServerError, True),
        (400, {"type": "error", "error": {"type": "invalid_request_error", "message": "bad"}}, LLMError, False),
    ],
)
def test_claude_error_classification(status, body, error, retryable):
    adapter = _claude(lambda request: httpx2.Response(status, json=body))
    with pytest.raises(error) as exc:
        adapter.complete(
            LLMRequest(model="claude-opus-5-5", messages=({"role": "user", "content": "x"},), max_tokens=5)
        )
    assert exc.value.retryable is retryable
    if error is LLMRefusal:
        assert exc.value.usage == (120, 30)  # 拒答也计费，网关要记账


def test_claude_timeout_is_retryable():
    def handler(request):
        raise httpx2.ReadTimeout("slow", request=request)

    with pytest.raises(LLMTimeout):
        _claude(handler).complete(LLMRequest(model="claude-opus-5-5", messages=({"role": "user", "content": "x"},),
                                             max_tokens=5))  # fmt: skip


def _compat(handler) -> OpenAICompatAdapter:
    return OpenAICompatAdapter("https://llm.example.com/v1/", "sk-x", 30, transport=httpx.MockTransport(handler))


def test_openai_compat_request_and_errors():
    seen = []

    def ok(request):
        seen.append((str(request.url), request.headers["authorization"], json.loads(request.content)))
        choice = {"message": {"content": "{}"}, "finish_reason": "stop"}
        usage = {"prompt_tokens": 7, "completion_tokens": 3}
        return httpx.Response(200, json={"model": "m-1", "choices": [choice], "usage": usage})

    resp = _compat(ok).complete(LLMRequest(model="m-1", messages=({"role": "user", "content": "x"},), max_tokens=9,
                                           system="sys", temperature=0.2, json_schema={"type": "object"}))  # fmt: skip
    url, auth, body = seen[0]
    assert url == "https://llm.example.com/v1/chat/completions" and auth == "Bearer sk-x"
    assert body["response_format"] == {"type": "json_object"} and body["stream"] is False
    assert body["messages"][0] == {"role": "system", "content": "sys"} and body["temperature"] == 0.2
    assert (resp.input_tokens, resp.output_tokens) == (7, 3)
    req = LLMRequest(model="m-1", messages=({"role": "user", "content": "x"},), max_tokens=9)
    with pytest.raises(LLMServerError):
        _compat(lambda r: httpx.Response(429)).complete(req)
    with pytest.raises(LLMError) as exc:
        _compat(lambda r: httpx.Response(401, text="no")).complete(req)
    assert not exc.value.retryable
    truncated = {"choices": [{"message": {"content": "{"}, "finish_reason": "length"}], "usage": {"prompt_tokens": 1}}
    with pytest.raises(LLMError, match="截断"):
        _compat(lambda r: httpx.Response(200, json=truncated)).complete(req)


def test_claude_web_search_tool_pause_turn_and_search_count():
    """方向分析：带联网搜索工具、不发结构化输出；pause_turn 原样回传续写，token 与搜索次数累加。"""
    seen = []
    paused = {
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "stop_reason": "pause_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 100, "output_tokens": 20, "server_tool_use": {"web_search_requests": 2}},
        "content": [{"type": "text", "text": "先查一下。"},
                    {"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search",
                     "input": {"query": "蛋白粉"}}],
    }  # fmt: skip
    done = _message('{"audiences": []}')
    done["usage"]["server_tool_use"] = {"web_search_requests": 1}

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx2.Response(200, json=paused if len(seen) == 1 else done)

    options = {"effort": "medium", "web_search": {"max_uses": 5}}
    req = LLMRequest(model="claude-opus-5-5", messages=({"role": "user", "content": "分析"},), max_tokens=16000,
                     options=options, json_schema={"type": "object"})  # fmt: skip
    resp = _claude(handler).complete(req)
    first, second = seen
    assert first["tools"] == [{"type": "web_search_20260209", "name": "web_search", "max_uses": 5}]
    assert first["output_config"] == {"effort": "medium"}  # 联网时不带 format
    assert second["messages"][0] == {"role": "user", "content": "分析"}
    assert (
        second["messages"][1]["role"] == "assistant"
        and second["messages"][1]["content"][1]["type"] == "server_tool_use"
    )
    assert len(second["messages"]) == 2  # 不加「继续」之类的用户消息
    assert resp.text == '先查一下。{"audiences": []}' and resp.tool_calls == {"web_search": 3}
    assert (resp.input_tokens, resp.output_tokens) == (220, 50)


def test_gateway_parse_takes_last_json_object_and_tool_cost():
    from decimal import Decimal

    from app.llm import gateway
    from app.llm.schemas.lexicon import ClassifyOut

    item = '{"id": 1, "category": "scene_pain", "tier": "core", "reason": "x"}'
    text = '根据搜索结果：{"note": 1}\n最终结果：{"items": [' + item + "]}"
    assert gateway._parse(text, ClassifyOut).items[0].id == 1
    with pytest.raises(ValueError):
        gateway._parse("没有 JSON", ClassifyOut)
    prices = {"fx": {"USD": "7.20"}, "tools": {"anthropic/web_search": {"per_call": "0.01", "currency": "USD"}}}
    assert gateway.tool_cost(prices, "anthropic", {"web_search": 3}) == Decimal("0.2160")
    assert gateway.tool_cost(prices, "deepseek", {"web_search": 1}) is None
