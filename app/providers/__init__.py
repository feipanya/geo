"""检测数据源适配层（B-01，《技术方案》§6，《开发执行方案》§3）。

下游代码只依赖 base.py 里的内部结构，不出现任何供应商字段名（CI 检查）。
"""

from functools import lru_cache

from app.config import get_settings
from app.providers.base import GeoProvider


@lru_cache
def get_provider(name: str | None = None) -> GeoProvider:
    name = name or get_settings().effective_provider
    if name == "mock":
        from app.providers.mock import MockProvider

        return MockProvider()
    if name == "molizhishu":
        from app.providers.molizhishu import MolizhishuProvider

        return MolizhishuProvider()
    raise ValueError(f"未知的检测数据源：{name}")
