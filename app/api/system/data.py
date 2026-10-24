"""/api/system 客户数据（M6，仅 owner）：客户数据导出（H-20）。保留期与删除在后续批次加到同一处。

路径参数叫 ws_id（/api/admin 下的 workspace_id 是「按客户作用域」的约定，越权测试按它枚举）。
"""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Path
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.api.deps import ActorDep, OwnerDep
from app.services import data_export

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
