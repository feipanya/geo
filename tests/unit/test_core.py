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


def test_heartbeat_reads_dotenv_when_cron_has_no_env(monkeypatch, tmp_path):
    """宝塔计划任务不带环境变量，心跳地址要能从 .env 读到，否则外部心跳永远不报到（A-15）。"""
    from app.core import heartbeat

    (tmp_path / ".env").write_text("HEARTBEAT_URL_ENQUEUE_CORE=https://hc.example/abc\n")
    monkeypatch.setenv("GEO_DOTENV", str(tmp_path / ".env"))  # 测试默认不读 .env（none），这里指向临时文件
    monkeypatch.delenv("HEARTBEAT_URL_ENQUEUE_CORE", raising=False)
    heartbeat._dotenv.cache_clear()
    sent: list[str] = []
    monkeypatch.setattr(
        heartbeat.httpx, "post", lambda url, **_: sent.append(url) or type("R", (), {"status_code": 200})
    )
    try:
        with heartbeat.heartbeat("enqueue-core"):
            pass
        with pytest.raises(RuntimeError), heartbeat.heartbeat("enqueue-core"):
            raise RuntimeError
        assert sent == [
            "https://hc.example/abc/start",
            "https://hc.example/abc",
            "https://hc.example/abc/start",
            "https://hc.example/abc/fail",
        ]
        assert heartbeat.heartbeat_url("poll") is None
        monkeypatch.setenv("HEARTBEAT_URL_ENQUEUE_CORE", "https://hc.example/env")
        assert heartbeat.heartbeat_url("enqueue-core") == "https://hc.example/env"  # 环境变量优先
        monkeypatch.delenv("HEARTBEAT_URL_ENQUEUE_CORE")
        monkeypatch.setenv("GEO_DOTENV", "none")
        monkeypatch.chdir(tmp_path)  # 当前目录下真有一个叫 none 的文件也不读：none 是开关，不是文件名
        (tmp_path / "none").write_text("HEARTBEAT_URL_ENQUEUE_CORE=https://hc.example/none\n")
        heartbeat._dotenv.cache_clear()
        assert heartbeat.heartbeat_url("enqueue-core") is None  # 测试（含部署前的越权测试）不读 .env
    finally:
        heartbeat._dotenv.cache_clear()


def test_tests_never_read_project_dotenv():
    """部署前在服务器上跑越权测试时，项目根目录的 .env 是生产配置：测试一律不读（M7 第 3 批）。"""
    from app.config import Settings, dotenv_path

    assert dotenv_path() is None
    assert Settings.model_config["env_file"] is None
