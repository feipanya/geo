"""金额：全链路 Decimal，对外输出字符串（I-07，《API 接口规范》§1.6）。"""

import json
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

FOUR_PLACES = Decimal("0.0001")


def json_loads_decimal(raw: str | bytes) -> Any:
    """解析供应商响应。不能用 resp.json()——它会先把 0.18 变成二进制 float。"""
    return json.loads(raw, parse_float=Decimal)


def to_amount(value: Decimal | int | str) -> Decimal:
    if isinstance(value, float):
        raise TypeError("金额不接受 float，请传 Decimal / int / str")
    return Decimal(value).quantize(FOUR_PLACES, rounding=ROUND_HALF_UP)


def to_api_str(value: Decimal) -> str:
    return str(to_amount(value))
