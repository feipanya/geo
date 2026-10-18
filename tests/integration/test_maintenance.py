"""H-16 分区（含子分区权限自检与补救）、H-17 备份记录与恢复演练登记。"""

from datetime import timedelta

import pytest
from sqlalchemy import create_engine, delete, text

from app import cli
from app.config import get_settings
from app.core.timeutil import biz_date, utcnow
from app.db.models import BackupRecord
from app.db.session import system_session
from app.services import maintenance
from tests.integration.test_pipeline import alert_titles


@pytest.fixture
def owner(make_user, login):
    return login(make_user([("owner", None)], mfa=True))


@pytest.fixture
def no_backups():
    with system_session() as s, s.begin():  # 系统级表：每个测试从空开始
        s.execute(delete(BackupRecord))
    yield
    with system_session() as s, s.begin():
        s.execute(delete(BackupRecord))


def _admin(sql: str) -> None:
    engine = create_engine(get_settings().migration_database_url.get_secret_value())
    with engine.begin() as conn:
        conn.execute(text(sql))
    engine.dispose()


def test_partitions_status_leak_check_and_repair(client, owner, make_user, login, make_workspace):
    assert (
        client.get("/api/system/partitions", headers=login(make_user([("operator", make_workspace())]))).status_code
        == 403
    )
    rows = {p["table"]: p for p in client.get("/api/system/partitions", headers=owner).json()}
    assert set(rows) == set(maintenance.PARENTS)
    assert all(p["level"] == "ok" and p["months_ahead"] >= 2 for p in rows.values()), rows
    assert not any(x["leaked"] for p in rows.values() for x in p["partitions"])

    child = f"raw_answer_{biz_date():%Y%m}"
    _admin(f"GRANT SELECT ON {child} TO geo_app")  # 模拟手写 CREATE TABLE ... PARTITION OF 漏收权限
    rows = {p["table"]: p for p in client.get("/api/system/partitions", headers=owner).json()}
    assert rows["raw_answer"]["level"] == "error" and child in rows["raw_answer"]["detail"]
    assert next(x for x in rows["raw_answer"]["partitions"] if x["name"] == child)["leaked"] is True
    r = client.post("/api/system/partitions/create", headers=owner, json={"months": 4})  # 补建会顺带收回权限
    rows = {p["table"]: p for p in r.json()}
    assert r.status_code == 200 and rows["raw_answer"]["level"] == "ok" and rows["raw_answer"]["months_ahead"] >= 4

    later = {p.table: p for p in maintenance.partitions(today=biz_date() + timedelta(days=400))}
    assert later["audit_log"].level == "error" and "本月的分区不存在" in later["audit_log"].detail


def test_backup_records_and_drills(client, owner, no_backups):
    st = client.get("/api/system/backups", headers=owner).json()
    assert st["backup_level"] == "error" and st["drill_level"] == "warn"  # 从没备份过、从没演练过

    started = (utcnow() - timedelta(minutes=3)).isoformat()
    assert cli.main(["record-backup", "--status", "succeeded", "--file", "geo_x.dump.age", "--size", "2048",
                     "--started-at", started]) == 0  # fmt: skip
    st = client.get("/api/system/backups", headers=owner).json()
    assert st["backup_level"] == "ok" and st["backups"][0]["size_bytes"] == 2048 and st["hours_since_success"] < 1
    assert cli.main(["record-backup", "--status", "failed", "--step", "上传到 OSS"]) == 0
    st = client.get("/api/system/backups", headers=owner).json()
    assert st["backup_level"] == "warn" and st["consecutive_failures"] == 1
    assert st["backups"][0]["detail"] == {"failed_step": "上传到 OSS"} and "数据库备份失败" in alert_titles()
    assert maintenance.backup_status(utcnow() + timedelta(hours=30)).backup_level == "warn"
    assert maintenance.backup_status(utcnow() + timedelta(hours=60)).backup_level == "error"

    body = {"status": "succeeded", "file_name": "geo_x.dump.age", "rows_checked": True, "privileges_ok": True,
            "started_at": (utcnow() - timedelta(minutes=40)).isoformat(), "finished_at": utcnow().isoformat(),
            "note": "恢复到临时库，raw_answer 行数一致"}  # fmt: skip
    assert (
        client.post(
            "/api/system/backups/drills", headers=owner, json={**body, "finished_at": "2026-01-01T10:00:00"}
        ).status_code
        == 422
    )
    r = client.post("/api/system/backups/drills", headers=owner, json=body)
    st = r.json()
    assert r.status_code == 201 and st["drill_level"] == "ok" and st["days_since_drill"] == 0
    assert st["drills"][0]["detail"] == {"rows_checked": True, "privileges_ok": True, "minutes": 40}
    assert st["drills"][0]["created_by"] and st["drills"][0]["note"].startswith("恢复到临时库")
    assert maintenance.backup_status(utcnow() + timedelta(days=40)).drill_level == "warn"  # 每月一次
