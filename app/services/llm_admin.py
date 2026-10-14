"""大模型配置的运维动作：导入 prompt 基线（sync-prompts）。

app/prompts/v{n}/*.md 是基线（进版本库），运行时只读 prompt_template。导入规则：
已存在的 task_type + version 一律跳过、不覆盖（线上可能已在线编辑过）；某个任务还没有任何启用版本时，
把刚导入的版本设为启用。文件格式不对（未声明的变量等）直接报错，不导入半截。
"""

from dataclasses import dataclass

from sqlalchemy import select

from app.db.models import PromptTemplate
from app.db.session import system_session
from app.llm import prompts


@dataclass
class SyncResult:
    added: list[str]
    skipped: list[str]
    activated: list[str]


def sync_prompts() -> SyncResult:
    parsed = []
    for path in prompts.baseline_files():
        content = path.read_text(encoding="utf-8")
        parsed.append((prompts.parse(content), content))  # 先全部校验通过再写库
    result = SyncResult([], [], [])
    with system_session() as s, s.begin():
        for p, content in parsed:
            key = f"{p.task_type}/{p.version}"
            exists = s.scalar(
                select(PromptTemplate.id).where(
                    PromptTemplate.task_type == p.task_type, PromptTemplate.version == p.version
                )
            )
            if exists:
                result.skipped.append(key)
                continue
            has_active = s.scalar(
                select(PromptTemplate.id).where(PromptTemplate.task_type == p.task_type, PromptTemplate.is_active)
            )
            s.add(PromptTemplate(task_type=p.task_type, version=p.version, content=content, is_active=not has_active))
            s.flush()
            result.added.append(key)
            if not has_active:
                result.activated.append(key)
    return result
