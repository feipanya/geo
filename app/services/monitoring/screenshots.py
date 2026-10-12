"""截图转存（B-17，《开发执行方案》§3.6）。

- 独立任务，不阻塞结果入库；失败只影响 screenshot_oss_key，由清扫任务补传
- 下载到内存（有大小上限）再上传，本地不落临时文件
- key 确定性生成：screenshots/{workspace_id}/{YYYYMM}/{provider_subtask_id}.{ext}，重复上传覆盖同一对象
- screenshot_oss_key：NULL = 待转存；"" = 本条没有截图；其余 = 已转存的 OSS key
- 供应商截图链接 180 天失效：入库超过 7 天仍未转存的告警（《运维手册》§3.8）
"""

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import func, select, update

from app.core.logging import get_logger
from app.core.storage import get_storage
from app.core.timeutil import biz_date
from app.db.models import RawAnswer
from app.db.session import system_session
from app.providers import get_provider
from app.services import alerts

log = get_logger(__name__)
MAX_SCREENSHOT_BYTES = 20 * 1024 * 1024
SCAN_DAYS = 170  # 留 10 天余量，超过 180 天供应商链接已失效
BACKLOG_ALERT_AFTER = timedelta(days=7)
_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}


def screenshot_key(workspace_id: int, run_date: date, provider_subtask_id: int, content_type: str) -> str:
    return f"screenshots/{workspace_id}/{run_date:%Y%m}/{provider_subtask_id}.{_EXT.get(content_type, 'bin')}"


def transfer(answer_id: int, run_date: date) -> bool:
    with system_session() as s:
        row = s.get(RawAnswer, (answer_id, run_date))
        if row is None or row.screenshot_oss_key is not None:
            return False
        provider_name, raw = row.provider, dict(row.raw_response)
        workspace_id, subtask_id = row.workspace_id, row.provider_subtask_id or row.id
    provider = get_provider(provider_name)
    url = provider.screenshot_url_from_raw(raw)
    if not url:
        _set_key(answer_id, run_date, "")
        return False
    data, content_type = provider.download_screenshot(url, max_bytes=MAX_SCREENSHOT_BYTES)
    key = screenshot_key(workspace_id, run_date, subtask_id, content_type)
    get_storage().put(key, data, content_type)
    _set_key(answer_id, run_date, key)
    return True


def _set_key(answer_id: int, run_date: date, key: str) -> None:
    with system_session() as s, s.begin():
        s.execute(
            update(RawAnswer)
            .where(RawAnswer.id == answer_id, RawAnswer.run_date == run_date, RawAnswer.screenshot_oss_key.is_(None))
            .values(screenshot_oss_key=key)
        )


def pending(limit: int = 500) -> list[tuple[int, date]]:
    since = biz_date() - timedelta(days=SCAN_DAYS)
    with system_session() as s:
        return [
            (r.id, r.run_date)
            for r in s.execute(
                select(RawAnswer.id, RawAnswer.run_date)
                .where(RawAnswer.run_date >= since, RawAnswer.screenshot_oss_key.is_(None))
                .order_by(RawAnswer.run_date, RawAnswer.id)
                .limit(limit)
            )
        ]


@dataclass(frozen=True)
class SweepReport:
    transferred: int
    failed: int
    stale_backlog: int


def sweep(limit: int = 500) -> SweepReport:
    ok = failed = 0
    for answer_id, run_date in pending(limit):
        try:
            ok += int(transfer(answer_id, run_date))
        except Exception as exc:  # noqa: BLE001 — 单条失败不影响其余，留到下次清扫
            failed += 1
            log.warning("screenshot_transfer_failed", answer_id=answer_id, error=str(exc)[:200])
    with system_session() as s:
        stale = (
            s.scalar(
                select(func.count())
                .select_from(RawAnswer)
                .where(
                    RawAnswer.screenshot_oss_key.is_(None),
                    RawAnswer.run_date >= biz_date() - timedelta(days=SCAN_DAYS),
                    RawAnswer.run_date < biz_date() - BACKLOG_ALERT_AFTER,
                )
            )
            or 0
        )
    if stale:
        alerts.raise_alert(
            "task_failure", alerts.Level.HIGH, f"截图转存堆积：{stale} 条超过 7 天未转存",
            "供应商截图链接 180 天后失效，堆积不处理会造成不可逆的证据丢失。排查见《运维手册》§3.8",
        )  # fmt: skip
    return SweepReport(transferred=ok, failed=failed, stale_backlog=stale)
