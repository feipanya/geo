"""分析类任务的输出 Schema（pydantic）。同一份定义既生成给模型的 JSON Schema，也用来校验返回。

生成给模型时按结构化输出的限制处理：去掉长度、数值等不支持的约束，对象一律 additionalProperties: false，
全部属性列为 required（可空的用 null）。本地校验仍按 pydantic 模型的完整约束来，长度超了照样不合格。
"""

from typing import Any

from pydantic import BaseModel

UNSUPPORTED = frozenset({
    "minLength", "maxLength", "pattern", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
    "multipleOf", "minItems", "maxItems", "uniqueItems", "default", "title",
})  # fmt: skip


def structured_schema(model: type[BaseModel]) -> dict[str, Any]:
    def clean(node: Any) -> Any:
        if isinstance(node, dict):
            out = {k: clean(v) for k, v in node.items() if k not in UNSUPPORTED}
            if out.get("type") == "object" and "properties" in out:
                out["additionalProperties"] = False
                out["required"] = list(out["properties"])
            return out
        if isinstance(node, list):
            return [clean(v) for v in node]
        return node

    return clean(model.model_json_schema())
