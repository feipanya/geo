"""OpenAI 兼容接口适配器：国内主流模型（DeepSeek、通义、豆包、Kimi 等）大多提供 /chat/completions。

用已有的 httpx，不加依赖；一律非流式。结构化输出用 response_format = json_object（各家对 json_schema
的支持参差不齐），返回后由网关用 pydantic 校验，不合格带上错误重试一次。
"""

import json
from typing import Any

import httpx

from app.llm.base import EmbedResponse, LLMError, LLMRequest, LLMResponse, LLMServerError, LLMTimeout


class OpenAICompatAdapter:
    def __init__(self, base_url: str, api_key: str, timeout: float, transport: httpx.BaseTransport | None = None):
        self.client = httpx.Client(
            base_url=base_url.rstrip("/"), timeout=timeout, transport=transport,
            headers={"Authorization": f"Bearer {api_key}"},
        )  # fmt: skip

    def _post(self, path: str, body: dict[str, Any], model: str) -> dict[str, Any]:
        try:
            resp = self.client.post(path, json=body)
        except httpx.TimeoutException as exc:
            raise LLMTimeout(f"{model} 超时") from exc
        except httpx.HTTPError as exc:
            raise LLMServerError(f"{model} 连接失败：{type(exc).__name__}") from exc
        if resp.status_code == 429 or resp.status_code >= 500:
            raise LLMServerError(f"{model} 返回 {resp.status_code}")
        if resp.status_code >= 400:
            raise LLMError(f"{model} 返回 {resp.status_code}：{resp.text[:300]}")
        try:
            return json.loads(resp.text)
        except ValueError as exc:
            raise LLMServerError(f"{model} 返回了无法解析的响应") from exc

    def embed(self, model: str, texts: list[str], dimensions: int) -> EmbedResponse:
        """/embeddings：OpenAI 兼容接口的标准格式，按 index 还原输入顺序。"""
        body = {"model": model, "input": texts, "dimensions": dimensions, "encoding_format": "float"}
        data = self._post("/embeddings", body, model)
        try:
            items = sorted(data["data"], key=lambda d: d["index"])
            vectors = [[float(x) for x in item["embedding"]] for item in items]
        except (KeyError, TypeError, ValueError) as exc:
            raise LLMServerError(f"{model} 返回了无法解析的向量") from exc
        usage = data.get("usage") or {}
        return EmbedResponse(vectors, int(usage.get("prompt_tokens") or usage.get("total_tokens") or 0))

    def complete(self, req: LLMRequest) -> LLMResponse:
        messages = ([{"role": "system", "content": req.system}] if req.system else []) + list(req.messages)
        body: dict[str, Any] = {"model": req.model, "messages": messages, "max_tokens": req.max_tokens, "stream": False}
        if req.temperature is not None:
            body["temperature"] = req.temperature
        if req.json_schema is not None:
            body["response_format"] = {"type": "json_object"}
        data = self._post("/chat/completions", body, req.model)
        try:
            choice = data["choices"][0]
            text = choice["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMServerError(f"{req.model} 返回了无法解析的响应") from exc
        usage = data.get("usage") or {}
        if choice.get("finish_reason") == "length":
            err = LLMError(f"输出被 max_tokens（{req.max_tokens}）截断，调大路由的 max_tokens")
            err.usage = (int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0))
            raise err
        return LLMResponse(
            text=text, model=data.get("model") or req.model, input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0), stop_reason=choice.get("finish_reason"),
        )  # fmt: skip
