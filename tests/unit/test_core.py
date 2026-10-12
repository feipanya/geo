from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.core.money import json_loads_decimal, to_amount, to_api_str
from app.core.sentry import before_send, scrub_hook_secret
from app.core.timeutil import biz_date


def test_biz_date_uses_beijing_time_across_midnight():
    # UTC 16:30 = 北京时间次日 00:30，业务日期应算次日（I-06）
    assert biz_date(datetime(2026, 10, 9, 16, 30, tzinfo=UTC)).isoformat() == "2026-10-10"
    assert biz_date(datetime(2026, 10, 9, 15, 59, tzinfo=UTC)).isoformat() == "2026-10-09"


def test_biz_date_rejects_naive_datetime():
    with pytest.raises(ValueError):
        biz_date(datetime(2026, 10, 10, 12, 0))  # noqa: DTZ001


def test_json_amount_is_exact_decimal():
    data = json_loads_decimal('{"amount": 0.18}')
    assert data["amount"] == Decimal("0.18")
    assert sum([data["amount"]] * 3) == Decimal("0.54")  # float 会得到 0.5399999999999999


def test_amount_rejects_float_and_formats_as_string():
    with pytest.raises(TypeError):
        to_amount(0.18)  # type: ignore[arg-type]
    assert to_api_str(Decimal("589.4")) == "589.4000"


def test_hook_secret_scrubbed_everywhere():
    assert scrub_hook_secret("POST /hook/mlzs/abc123secret?x=1") == "POST /hook/mlzs/***?x=1"
    event = {
        "request": {"url": "https://geo.example.com/hook/mlzs/s3cr3t"},
        "breadcrumbs": [{"message": "GET /hook/mlzs/s3cr3t done"}],
    }
    scrubbed = before_send(event, {})
    assert "s3cr3t" not in str(scrubbed)
