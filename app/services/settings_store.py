"""system_setting 的读写：跨进程共享的少量运行时开关（如提交暂停）。"""

from typing import Any

from sqlalchemy.dialects.postgresql import insert

from app.core.timeutil import utcnow
from app.db.models import SystemSetting
from app.db.session import system_session

SUBMISSION_PAUSED = "submission_paused"  # {"reason": ..., "since": ..., "auto_resume": bool}
PROVIDER_BALANCE = "provider_balance"  # {"amount": "...", "checked_at": ...}
METRIC_BREAKS = "metric_breaks"  # {"items": [{"date": "YYYY-MM-DD", "label": "...", "created_at": ...}]}，D-07 / H-12


def get(key: str) -> dict[str, Any] | None:
    with system_session() as s:
        row = s.get(SystemSetting, key)
        return dict(row.value) if row else None


def put(key: str, value: dict[str, Any], description: str | None = None) -> None:
    with system_session() as s, s.begin():
        stmt = insert(SystemSetting).values(key=key, value=value, description=description, updated_at=utcnow())
        s.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={"value": value, "updated_at": utcnow()}))


def delete(key: str) -> None:
    with system_session() as s, s.begin():
        row = s.get(SystemSetting, key)
        if row:
            s.delete(row)
