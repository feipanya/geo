"""分区（H-16）与备份 / 恢复演练（H-17），仅 owner（《API 接口规范》§8「数据与运维」）。"""

from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.deps import ActorDep, OwnerDep
from app.core.errors import Unprocessable
from app.core.timeutil import utcnow
from app.services import maintenance, partition_archive

router = APIRouter(prefix="/api/system", tags=["system"])
Level = Literal["ok", "warn", "error"]


# ---- H-16 分区 -----------------------------------------------------------------------------


class PartitionOut(BaseModel):
    name: str
    month: date | None
    rows: int = Field(description="行数估计（统计信息）")
    size_bytes: int
    leaked: bool = Field(description="geo_app 对这个子分区有权限（应为 false）")
    archived_rows: int | None = Field(description="已归档并校验（M6，archive-partitions）时的行数；没归档为 null")


class PartitionParentOut(BaseModel):
    table: str
    latest: date | None = Field(description="已建到哪个月")
    months_ahead: int | None = Field(description="已建到本月之后的第几个月")
    level: Level
    detail: str
    partitions: list[PartitionOut]


def _partitions() -> list[PartitionParentOut]:
    archived = partition_archive.archived_months()
    return [
        PartitionParentOut(
            table=p.table,
            latest=p.latest,
            months_ahead=p.months_ahead,
            level=p.level,
            detail=p.detail,
            partitions=[PartitionOut(**vars(x), archived_rows=archived.get(x.name)) for x in p.partitions],
        )  # fmt: skip
        for p in maintenance.partitions()
    ]


@router.get("/partitions")
def partitions(_owner: OwnerDep) -> list[PartitionParentOut]:
    """各分区父表已建到哪个月、子分区大小，以及子分区权限自检。"""
    return _partitions()


class CreatePartitionsIn(BaseModel):
    months: int = Field(default=3, ge=1, le=12, description="建到本月之后的第几个月")


@router.post("/partitions/create")
def create_partitions(body: CreatePartitionsIn, _owner: OwnerDep, actor: ActorDep) -> list[PartitionParentOut]:
    """补建未来分区（幂等，用迁移角色调用 create_monthly_partitions()，顺带收回子分区上 geo_app 的权限）。
    旧分区的归档由 archive-partitions 计划任务做（导出、校验、登记），删除按《运维手册》§5.3 手工执行，不做成按钮。"""
    maintenance.create_partitions(body.months, actor)
    return _partitions()


# ---- H-17 备份与恢复演练 ---------------------------------------------------------------------


class BackupRecordOut(BaseModel):
    id: int
    status: str
    started_at: datetime | None
    finished_at: datetime
    file_name: str | None
    size_bytes: int | None
    detail: dict | None
    note: str | None
    created_by: str | None = Field(description="演练的登记人；脚本写入为 null")


class BackupsOut(BaseModel):
    backups: list[BackupRecordOut] = Field(description="最近 30 次备份，新的在前")
    drills: list[BackupRecordOut] = Field(description="最近 12 次恢复演练")
    consecutive_failures: int
    last_success_at: datetime | None
    hours_since_success: float | None
    backup_level: Level
    backup_detail: str
    last_drill_at: datetime | None
    days_since_drill: int | None
    drill_level: Level
    drill_detail: str


def _record_out(pair) -> BackupRecordOut:
    r, email = pair
    return BackupRecordOut(id=r.id, status=r.status, started_at=r.started_at, finished_at=r.finished_at,
                           file_name=r.file_name, size_bytes=r.size_bytes, detail=r.detail, note=r.note,
                           created_by=email)  # fmt: skip


@router.get("/backups")
def backups(_owner: OwnerDep) -> BackupsOut:
    st = maintenance.backup_status()
    return BackupsOut(
        backups=[_record_out(x) for x in st.backups], drills=[_record_out(x) for x in st.drills],
        consecutive_failures=st.consecutive_failures, last_success_at=st.last_success_at,
        hours_since_success=st.hours_since_success, backup_level=st.backup_level, backup_detail=st.backup_detail,
        last_drill_at=st.last_drill_at, days_since_drill=st.days_since_drill, drill_level=st.drill_level,
        drill_detail=st.drill_detail,
    )  # fmt: skip


class DrillIn(BaseModel):
    status: Literal["succeeded", "failed"]
    file_name: str | None = Field(default=None, max_length=200, description="用的哪一份备份")
    started_at: datetime | None = None
    finished_at: datetime | None = None
    rows_checked: bool = Field(description="恢复后核对过关键表行数")
    privileges_ok: bool = Field(description="恢复后权限自检（check_privileges.sql）通过")
    note: str = Field(min_length=1, max_length=1000, description="恢复了什么、遇到的问题")


@router.post("/backups/drills", status_code=201)
def record_drill(body: DrillIn, _owner: OwnerDep, actor: ActorDep) -> BackupsOut:
    """登记一次恢复演练（《运维手册》§5.2，每月一次）。"""
    for t in (body.started_at, body.finished_at):
        if t is not None and t.tzinfo is None:
            raise Unprocessable("时间必须带时区（《API 接口规范》§1.6）")
    if body.finished_at and body.finished_at > utcnow():
        raise Unprocessable("结束时间不能晚于现在")
    if body.started_at and body.finished_at and body.started_at > body.finished_at:
        raise Unprocessable("开始时间晚于结束时间")
    minutes = (
        round((body.finished_at - body.started_at).total_seconds() / 60)
        if body.started_at and body.finished_at
        else None
    )
    detail = {"rows_checked": body.rows_checked, "privileges_ok": body.privileges_ok, "minutes": minutes}
    maintenance.record_drill(body.status, actor, file_name=body.file_name, started_at=body.started_at,
                             finished_at=body.finished_at, detail=detail, note=body.note.strip())  # fmt: skip
    return backups(_owner)
