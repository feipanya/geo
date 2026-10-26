"""调度规则：实际监测模式、频率是否到期、每月运行次数（B-05，《数据库设计》§4 ④）。

入队切批与成本预估必须调用这里的同一套函数，否则预估和实际扣费会对不上。
"""

from datetime import date
from typing import Any

TIERS = ("core", "important", "longtail", "control")

# 月度换算按 30 天 / 4 周，与《技术方案》§4 的成本测算口径一致
DAYS_PER_MONTH = 30
WEEKS_PER_MONTH = 4


def effective_mode(*, use_reasoning: bool, tier_mode: str, platform_supports_reasoning: bool) -> str:
    """use_reasoning 只能把单题升级为深度模式，不能降级；平台不支持深度思考时一律 search。"""
    if not platform_supports_reasoning:
        return "search"
    if use_reasoning:
        return "reasoning_search"
    return tier_mode


def validate_frequency(frequency_type: str, detail: dict[str, Any] | None) -> dict[str, Any] | None:
    """校验并规范化频率配置；不合法抛 ValueError。"""
    detail = detail or {}
    if frequency_type == "daily":
        return None
    if frequency_type == "weekly":
        days = sorted(set(detail.get("weekdays") or []))
        if not days or not all(isinstance(d, int) and 1 <= d <= 7 for d in days):
            raise ValueError("每周频率需要 weekdays（1–7，周一为 1）")
        return {"weekdays": days}
    if frequency_type == "monthly":
        days = sorted(set(detail.get("days") or []))
        if not days or not all(isinstance(d, int) and 1 <= d <= 28 for d in days):
            raise ValueError("每月频率需要 days（1–28，避开大小月差异）")
        return {"days": days}
    raise ValueError(f"未知的频率类型：{frequency_type}")


def is_due(frequency_type: str, detail: dict[str, Any] | None, run_date: date) -> bool:
    if frequency_type == "daily":
        return True
    if frequency_type == "weekly":
        return run_date.isoweekday() in (detail or {}).get("weekdays", [])
    if frequency_type == "monthly":
        return run_date.day in (detail or {}).get("days", [])
    return False


def runs_per_month(frequency_type: str, detail: dict[str, Any] | None) -> int:
    if frequency_type == "daily":
        return DAYS_PER_MONTH
    if frequency_type == "weekly":
        return len((detail or {}).get("weekdays", [])) * WEEKS_PER_MONTH
    if frequency_type == "monthly":
        return len((detail or {}).get("days", []))
    return 0


def expand_platforms(platform_codes: list[str], dual_device: bool) -> list[str]:
    """双端对比：配置了 doubao 时追加 doubao_mobile（成本翻倍，只建议核心层开）。"""
    platforms = list(dict.fromkeys(platform_codes))
    if dual_device and "doubao" in platforms and "doubao_mobile" not in platforms:
        platforms.append("doubao_mobile")
    return platforms
