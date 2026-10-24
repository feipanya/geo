"""/api/system 客户数据（M6，仅 owner）：客户数据导出与删除（H-20）。保留期在客户详情里（routes.py）。

路径参数叫 ws_id（/api/admin 下的 workspace_id 是「按客户作用域」的约定，越权测试按它枚举）。
"""

from datetime import date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Path
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.api.deps import ActorDep, OwnerDep
from app.services import data_export, data_purge, workspaces

router = APIRouter(prefix="/api/system", tags=["system"])
WsId = Annotated[int, Path(ge=1)]
ExportId = Annotated[int, Path(ge=1)]


class DataExportIn(BaseModel):
    include_screenshots: bool = False


class DataExportSummary(BaseModel):
    brands: int = 0
    knowledge: int = 0
    questions: int = 0
    answers: int = 0
    sources: int = 0
    articles: int = 0
    reports: int = 0
    screenshots: int = 0


class DataExportOut(BaseModel):
    id: int
    status: Literal["queued", "running", "succeeded", "failed", "expired"]
    include_screenshots: bool
    size_bytes: int | None
    sha256: str | None
    summary: DataExportSummary | None
    error: str | None
    expires_at: datetime | None  # 成功后 7 天；过期后文件删除，记录留着
    download_count: int
    last_downloaded_at: datetime | None
    created_by: str | None  # 发起人邮箱
    created_at: datetime
    finished_at: datetime | None
    task_id: str | None  # 打包任务，进度经 /api/admin/tasks/{task_id} 查看


def _out(r: data_export.ExportRow) -> DataExportOut:
    e = r.export
    return DataExportOut(
        id=e.id, status=r.status, include_screenshots=e.include_screenshots, size_bytes=e.size_bytes, sha256=e.sha256,
        summary=DataExportSummary(**e.summary) if e.summary else None, error=r.error, expires_at=e.expires_at,
        download_count=e.download_count, last_downloaded_at=e.last_downloaded_at, created_by=r.created_by_email,
        created_at=e.created_at, finished_at=e.finished_at, task_id=r.task_id,
    )  # fmt: skip


@router.get("/workspaces/{ws_id}/data-exports")
def list_data_exports(_owner: OwnerDep, ws_id: WsId) -> list[DataExportOut]:
    return [_out(r) for r in data_export.list_exports(ws_id)]


@router.post("/workspaces/{ws_id}/data-exports", status_code=202)
def start_data_export(body: DataExportIn, _owner: OwnerDep, actor: ActorDep, ws_id: WsId) -> DataExportOut:
    """后台打包：成功后 7 天内可下载。数据已删除 409 `DATA_DELETED`；已有一份在打包 409 `EXPORT_RUNNING`。"""
    from app.tasks.content import export_workspace

    started = data_export.start(ws_id, body.include_screenshots, actor)
    export_workspace.delay(started.job_id, started.export_id)  # 记录已提交再派发
    return next(_out(r) for r in data_export.list_exports(ws_id) if r.export.id == started.export_id)


@router.get("/workspaces/{ws_id}/data-exports/{export_id}/download", response_class=StreamingResponse)
def download_data_export(_owner: OwnerDep, actor: ActorDep, ws_id: WsId, export_id: ExportId) -> StreamingResponse:
    """经鉴权流式返回 ZIP（不签发对象存储直链）；每次下载计数、写审计。过期 409 `EXPORT_EXPIRED`。"""
    d = data_export.download(ws_id, export_id, actor)
    headers = {"Content-Disposition": f'attachment; filename="{d.filename}"', "Cache-Control": "private, no-store"}
    if d.size is not None:
        headers["Content-Length"] = str(d.size)
    return StreamingResponse(d.chunks, media_type=data_export.ZIP_TYPE, headers=headers)


# ---- 客户数据删除（H-20，第 3 批） -----------------------------------------------------------------

BACKUP_NOTE = (
    "加密备份在备份桶里锁定 30 天、31 天后由桶的规则删除：已删除的数据最长还会在备份里留 31 天，到期自然消失。"
    "备份只用于灾难恢复，不会被拿来恢复单个客户"
)


class DeletionBlocker(BaseModel):
    code: str
    message: str


class DeletionExport(BaseModel):
    id: int
    created_at: datetime
    last_downloaded_at: datetime | None


class DeletionJob(BaseModel):
    task_id: str
    status: str
    error: str | None
    result: dict[str, Any] | None  # 各表删除行数、文件数、匿名的客户账号数
    created_at: datetime
    finished_at: datetime | None


class DataDeletionOut(BaseModel):
    workspace_name: str
    status: str
    data_deleted_at: datetime | None
    retain_until: date | None
    can_delete: bool
    blockers: list[DeletionBlocker]
    counts: dict[str, int]  # 要删的行数，按表（只列不为 0 的）
    latest_downloaded_export: DeletionExport | None  # 没有就得勾选「不导出直接删除」
    kept: list[str]
    backup_note: str
    last_job: DeletionJob | None


KEPT = ["审计日志（只能追加，客户有争议时这是证据）", "成本日汇总（按日、按来源的次数与金额，财务记录）",
        "客户记录本身（名称、套餐、服务期、服务费；联系人与备注清空）"]  # fmt: skip


def _deletion_out(ws_id: int) -> DataDeletionOut:
    p = data_purge.preview(ws_id)
    e, j = p.latest_export, p.last_job
    return DataDeletionOut(
        workspace_name=p.ws.name, status=p.ws.status, data_deleted_at=p.ws.data_deleted_at,
        retain_until=workspaces.retain_until(p.ws), can_delete=not p.blockers,
        blockers=[DeletionBlocker(code=c, message=m) for c, m in p.blockers], counts=p.counts,
        latest_downloaded_export=DeletionExport(id=e.id, created_at=e.created_at,
                                                last_downloaded_at=e.last_downloaded_at) if e else None,
        kept=KEPT, backup_note=BACKUP_NOTE,
        last_job=DeletionJob(task_id=str(j.public_id), status=j.status, error=j.error, result=j.result,
                             created_at=j.created_at, finished_at=j.finished_at) if j else None,
    )  # fmt: skip


class DataDeletionIn(BaseModel):
    confirm_name: str = Field(min_length=1, max_length=100)  # 与客户名逐字一致
    skip_export: bool = False  # 没下载过导出包时，明确选择不导出直接删除


@router.get("/workspaces/{ws_id}/data-deletion")
def data_deletion(_owner: OwnerDep, ws_id: WsId) -> DataDeletionOut:
    """删除前的预览：能不能删与原因、各表要删的行数、保留什么、备份说明、最近一次删除任务。"""
    return _deletion_out(ws_id)


@router.post("/workspaces/{ws_id}/data-deletion", status_code=202)
def start_data_deletion(body: DataDeletionIn, _owner: OwnerDep, actor: ActorDep, ws_id: WsId) -> DataDeletionOut:
    """不可逆。只有已终止的客户能删（409 `NOT_TERMINATED`）；客户名不一致 422 `CONFIRM_MISMATCH`；没下载过导出包
    且没勾选不导出 409 `EXPORT_REQUIRED`；还有后台任务 409 `JOB_RUNNING`；已在删 409 `DELETION_RUNNING`；
    已删 409 `DATA_DELETED`。后台删除，结束前做零残留扫描，通过才改为已归档。"""
    from app.tasks.jobs import purge_workspace

    started = data_purge.start(ws_id, body.confirm_name, body.skip_export, actor)
    purge_workspace.delay(started.job_id, ws_id, actor.user_id, actor.email)  # 任务已提交再派发
    return _deletion_out(ws_id)
