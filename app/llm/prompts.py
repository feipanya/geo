"""Prompt 的加载与渲染（《Prompt 设计规范》§2，《开发执行方案》§4.4）。

- 运行时只读数据库（prompt_template），在线编辑与 A/B 即时生效；app/prompts/v{n}/*.md 是基线，
  由 `python -m app.cli sync-prompts` 导入（已存在的 task_type + version 跳过，不覆盖）
- 文件格式：开头 front matter，`键: 值` 一行一项；列表用逗号分隔，truncate 写成 `变量=字数, ...`
- 渲染：必填变量为空即拒绝调用；超长变量截断并注明；某一行引用的变量为空时整行省略，不留 {{}} 或「无」
"""

import random
import re
from dataclasses import dataclass, field
from pathlib import Path

from app.llm.base import LLMError

PROMPT_DIR = Path(__file__).resolve().parents[1] / "prompts"
VAR = re.compile(r"\{\{(\w+)\}\}")
TRUNCATED = "\n……（内容过长，以上为部分内容）"


class PromptError(LLMError):
    code = "prompt_error"


@dataclass(frozen=True)
class Prompt:
    task_type: str
    version: str
    body: str
    variables: tuple[str, ...]
    required: frozenset[str] = frozenset()
    truncate: dict[str, int] = field(default_factory=dict)
    output: str = "json"


def parse(content: str) -> Prompt:
    if not content.startswith("---\n"):
        raise PromptError("prompt 缺少 front matter")
    head, _, body = content[4:].partition("\n---\n")
    meta: dict[str, str] = {}
    for line in head.splitlines():
        if line.strip():
            key, _, value = line.partition(":")
            meta[key.strip()] = value.strip()
    split = lambda v: tuple(x.strip() for x in v.split(",") if x.strip())  # noqa: E731
    truncate = {}
    for item in split(meta.get("truncate", "")):
        name, _, limit = item.partition("=")
        truncate[name.strip()] = int(limit)
    prompt = Prompt(
        task_type=meta["task"], version=meta["version"], body=body.strip() + "\n", variables=split(meta["variables"]),
        required=frozenset(split(meta.get("required", ""))), truncate=truncate, output=meta.get("output", "json"),
    )  # fmt: skip
    used = set(VAR.findall(prompt.body))
    if undeclared := used - set(prompt.variables):
        raise PromptError(f"{prompt.task_type}/{prompt.version} 用了未声明的变量：{', '.join(sorted(undeclared))}")
    if missing := (prompt.required | set(prompt.truncate)) - set(prompt.variables):
        raise PromptError(
            f"{prompt.task_type}/{prompt.version} 的 required/truncate 引用了未声明的变量：{sorted(missing)}"
        )
    return prompt


def render(prompt: Prompt, variables: dict[str, object]) -> str:
    values: dict[str, str] = {}
    for name in prompt.variables:
        raw = variables.get(name)
        text = "" if raw is None else str(raw).strip()
        limit = prompt.truncate.get(name)
        if limit and len(text) > limit:
            text = text[:limit] + TRUNCATED
        values[name] = text
    if empty := sorted(n for n in prompt.required if not values[n]):
        raise PromptError(f"{prompt.task_type} 缺少必填变量：{', '.join(empty)}")
    lines = []
    for line in prompt.body.splitlines():
        names = VAR.findall(line)
        if names and any(not values[n] for n in names):
            continue  # 空变量整行省略
        lines.append(VAR.sub(lambda m: values[m.group(1)], line))
    return "\n".join(lines).strip() + "\n"


def pick(candidates: list[tuple[str, str, int]]) -> tuple[str, str]:
    """多个启用版本时按 ab_weight 分流（H-15）。candidates: [(version, content, weight)]。"""
    weights = [max(w, 0) for _, _, w in candidates]
    if sum(weights) <= 0:
        weights = [1] * len(candidates)
    version, content, _ = random.choices(candidates, weights=weights, k=1)[0]  # noqa: S311  分流不涉及安全
    return version, content


def baseline_files() -> list[Path]:
    return sorted(PROMPT_DIR.glob("v*/*.md"))
