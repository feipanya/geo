"""复盘报告（G-01 / G-02，《API 接口规范》§7）：起草、改稿、两项校验、审阅、发布与撤回、PPTX 下载。

- 先认品牌再认权限：别的客户的品牌一律 404；本客户没有对应权限 403
- 读：能写稿的运营与审核员（未发布的报告不给客户角色看，客户只走 /api/client）
- 起草、改稿、重新起草：GENERATE_ARTICLE；标记已审：REVIEW_ARTICLE；发布、撤回：只给 owner（发布即客户可见）
- 起草走异步任务；派发 Celery 在拿到报告与任务 id 之后
"""

from datetime import date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.admin.common import brand_or_404
from app.api.client.reports import ClientReportView, report_view
from app.api.deps import ActorDep, WorkspaceAccess, require
from app.core.errors import Conflict, Forbidden, NotFound
from app.db.models import AppUser, AsyncJob, Brand, Report
from app.services import delivery, exports, reports
from app.services.audit import Actor
from app.services.permissions import Perm, allowed

router = APIRouter(prefix="/api/admin/workspaces/{workspace_id}/brands/{brand_id}/reports", tags=["reports"])
CanView = Annotated[WorkspaceAccess, Depends(require(Perm.VIEW_MONITOR))]
BrandId = Annotated[int, Path(ge=1)]
ReportId = Annotated[int, Path(ge=1)]


def _gate(access: WorkspaceAccess, brand_id: int, *perms: Perm) -> WorkspaceAccess:
    """先认品牌（404）再认权限（403）。perms 任一满足即可。"""
    brand_or_404(access, brand_id)
    if not any(allowed(set(access.roles), p) for p in perms):
        raise Forbidden()
    return access


def _reader(access: CanView, brand_id: BrandId) -> WorkspaceAccess:
    return _gate(access, brand_id, Perm.GENERATE_ARTICLE, Perm.REVIEW_ARTICLE)


def _writer(access: CanView, brand_id: BrandId) -> WorkspaceAccess:
    return _gate(access, brand_id, Perm.GENERATE_ARTICLE)


def _reviewer(access: CanView, brand_id: BrandId) -> WorkspaceAccess:
    return _gate(access, brand_id, Perm.REVIEW_ARTICLE)


def _owner(access: CanView, brand_id: BrandId) -> WorkspaceAccess:
    brand_or_404(access, brand_id)
    if not access.user.is_owner:
        raise Forbidden()
    return access


CanRead = Annotated[WorkspaceAccess, Depends(_reader)]
CanWrite = Annotated[WorkspaceAccess, Depends(_writer)]
CanReview = Annotated[WorkspaceAccess, Depends(_reviewer)]
OwnerOnly = Annotated[WorkspaceAccess, Depends(_owner)]


def _report_or_404(access: WorkspaceAccess, brand_id: int, report_id: int) -> Report:
    r = access.session.get(Report, report_id)
    if r is None or r.brand_id != brand_id:
        raise NotFound()
    return r


def _actor(access: WorkspaceAccess) -> Actor:
    return Actor(user_id=access.user.id, email=access.user.email)


# ---- 起草 ---------------------------------------------------------------------------------


class ReportCreateIn(BaseModel):
    period_start: date
    period_end: date = Field(description="不能晚于今天；周期不超过 92 天")
    platforms: list[str] | None = Field(default=None, max_length=20, description="只看这些平台；不传 = 全部")
    title: str | None = Field(default=None, max_length=120, description="不传则按品牌与周期生成")


class ReportStartedOut(BaseModel):
    report_id: int
    task_id: str


def _dispatch(started: reports.Started, workspace_id: int) -> ReportStartedOut:
    from app.tasks.content import generate_report

    generate_report.delay(started.job_id, workspace_id, started.report_id)
    return ReportStartedOut(report_id=started.report_id, task_id=started.task_id)


@router.post("", status_code=202)
def create_report(body: ReportCreateIn, access: CanWrite, brand_id: BrandId) -> ReportStartedOut:
    """会产生费用（调用模型一次）。数据快照在任务里算。"""
    started = reports.start(access.workspace_id, brand_id, body.period_start, body.period_end,
                            platforms=body.platforms, title=body.title, user_id=access.user.id)  # fmt: skip
    return _dispatch(started, access.workspace_id)


@router.post("/{report_id}/regenerate", status_code=202)
def regenerate_report(access: CanWrite, brand_id: BrandId, report_id: ReportId) -> ReportStartedOut:
    """同一周期、同样的平台与标题重新起草，生成新版本；旧版本原样留着。"""
    r = _report_or_404(access, brand_id, report_id)
    started = reports.start(access.workspace_id, brand_id, r.period_start, r.period_end,
                            platforms=r.platform_codes, title=r.title, user_id=access.user.id)  # fmt: skip
    return _dispatch(started, access.workspace_id)


# ---- 列表与详情 ----------------------------------------------------------------------------

Status = Literal["generating", "draft", "reviewed", "published", "failed"]


class ReportItem(BaseModel):
    id: int
    title: str
    period_start: date
    period_end: date
    platforms: list[str] | None
    version: int
    status: Status
    origin: Literal["manual", "scheduled"]
    error: str | None
    created_by: str | None
    created_at: datetime
    updated_at: datetime
    reviewed_at: datetime | None
    published_at: datetime | None


class ReportListOut(BaseModel):
    items: list[ReportItem]


def _names(access: WorkspaceAccess, ids: set[int | None]) -> dict[int, str]:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    return dict(access.session.execute(select(AppUser.id, AppUser.display_name).where(AppUser.id.in_(ids))).all())


def _item(r: Report, names: dict[int, str]) -> ReportItem:
    status, error = reports.effective_status(r)
    return ReportItem(
        id=r.id, title=r.title, period_start=r.period_start, period_end=r.period_end, platforms=r.platform_codes,
        version=r.version, status=status, origin=r.origin, error=error, created_by=names.get(r.created_by),
        created_at=r.created_at, updated_at=r.updated_at, reviewed_at=r.reviewed_at, published_at=r.published_at,
    )  # fmt: skip


@router.get("")
def list_reports(access: CanRead, brand_id: BrandId, limit: int = Query(default=100, ge=1, le=500)) -> ReportListOut:
    rows = access.session.scalars(
        select(Report).where(Report.brand_id == brand_id)
        .order_by(Report.period_end.desc(), Report.period_start.desc(), Report.version.desc()).limit(limit)
    ).all()  # fmt: skip
    names = _names(access, {r.created_by for r in rows})
    return ReportListOut(items=[_item(r, names) for r in rows])


class NumberFlag(BaseModel):
    value: str
    context: str


class TraceFlag(BaseModel):
    word: str
    context: str


class ReportChecksOut(BaseModel):
    """标给审阅人看，不自动拒绝。numbers：正文里在模型输入中找不到出处的数字；traces：工具、供应商、模型名称。"""

    numbers: list[NumberFlag]
    traces: list[TraceFlag]


class ReportVersion(BaseModel):
    id: int
    version: int
    status: Status


class ReportPushOut(BaseModel):
    """推送给客户（G-06）：发布后自动推，owner 可重推。结果里没有地址。"""

    channels_configured: bool
    pushed_at: datetime | None = Field(description="最近一次至少一个渠道推送成功的时间")
    result: dict[str, Any] | None = Field(description="最近一次推送各渠道的结果：{ok, status, errcode, errmsg, error}")


class ReportDetailOut(ReportItem):
    brand_name: str
    delivery_name: str = Field(description="交付品牌（白标）：预览与 PPTX 页脚用它，与客户看到的一致")
    content_md: str | None
    draft_md: str | None = Field(description="模型初稿；与终稿对比就是审阅人的修改量")
    model: str | None
    prompt_version: str | None
    reviewed_by: str | None
    data_as_of: datetime | None
    task_id: str | None = Field(description="起草中时的异步任务，轮询 /api/admin/tasks/{task_id}")
    view: ClientReportView | None = Field(description="图表与数据表（与客户端同一份）")
    next_plan: dict[str, Any] | None = Field(description="下期计划素材：只给模型与审阅人，不进客户端")
    llm_inputs: dict[str, str | None] | None = Field(description="本次起草的模型输入；数字校验以它为准")
    checks: ReportChecksOut | None
    versions: list[ReportVersion] = Field(description="同一周期的全部版本")
    push: ReportPushOut


def _detail(access: WorkspaceAccess, r: Report) -> ReportDetailOut:
    s = access.session
    names = _names(access, {r.created_by, r.reviewed_by})
    checks = reports.checks_of(r)
    task_id = None
    if r.status == "generating" and r.job_id:
        job = s.get(AsyncJob, r.job_id)
        task_id = str(job.public_id) if job else None
    siblings = s.execute(
        select(Report).where(Report.brand_id == r.brand_id, Report.period_start == r.period_start,
                             Report.period_end == r.period_end).order_by(Report.version)
    ).scalars().all()  # fmt: skip
    snap = r.data_snapshot or {}
    return ReportDetailOut(
        **_item(r, names).model_dump(), brand_name=s.get(Brand, r.brand_id).name,
        delivery_name=delivery.resolve(r.workspace_id).name, content_md=r.content_md, draft_md=r.draft_md,
        model=r.model, prompt_version=r.prompt_version, reviewed_by=names.get(r.reviewed_by), data_as_of=r.data_as_of,
        task_id=task_id, view=report_view(snap), next_plan=snap.get("next_plan"), llm_inputs=snap.get("llm_inputs"),
        checks=ReportChecksOut(numbers=checks.numbers, traces=checks.traces) if checks else None,
        versions=[ReportVersion(id=v.id, version=v.version, status=reports.effective_status(v)[0]) for v in siblings],
        push=ReportPushOut(channels_configured=delivery.push_targets(r.workspace_id).any(), pushed_at=r.pushed_at,
                           result=r.push_result),
    )  # fmt: skip


@router.get("/{report_id}")
def get_report(access: CanRead, brand_id: BrandId, report_id: ReportId) -> ReportDetailOut:
    return _detail(access, _report_or_404(access, brand_id, report_id))


# ---- 改稿与审阅发布 ------------------------------------------------------------------------


class ReportPatchIn(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    content_md: str | None = Field(default=None, max_length=50_000)


@router.patch("/{report_id}")
def update_report(body: ReportPatchIn, access: CanWrite, brand_id: BrandId, report_id: ReportId) -> ReportDetailOut:
    """已审的改稿退回草稿；已发布的不能改（409，要改先撤回）。"""
    r = _report_or_404(access, brand_id, report_id)
    reports.edit(access.session, r, title=body.title, content_md=body.content_md)
    access.session.flush()
    return _detail(access, r)


@router.post("/{report_id}/review")
def review_report(access: CanReview, brand_id: BrandId, report_id: ReportId) -> ReportDetailOut:
    r = _report_or_404(access, brand_id, report_id)
    reports.review(access.session, r, _actor(access))
    access.session.flush()
    return _detail(access, r)


@router.post("/{report_id}/publish")
def publish_report(access: OwnerOnly, actor: ActorDep, brand_id: BrandId, report_id: ReportId) -> ReportDetailOut:
    """须已审。发布即客户可见；同一周期之前发布的版本自动撤回。PPTX 在这一刻生成并存档。
    客户配置了推送渠道时，提交之后派发推送（异步，发布本身不等外部请求）。"""
    r = _report_or_404(access, brand_id, report_id)
    reports.publish_by_id(access.workspace_id, r.id, actor)
    _dispatch_push(access.workspace_id, r.id, actor)
    access.session.refresh(r)
    return _detail(access, r)


def _dispatch_push(workspace_id: int, report_id: int, actor: Actor) -> bool:
    from app.tasks.content import push_report

    if not delivery.push_targets(workspace_id).any():
        return False
    push_report.delay(workspace_id, report_id, actor.user_id, actor.email)
    return True


class PushQueuedOut(BaseModel):
    queued: bool


@router.post("/{report_id}/send", status_code=202)
def send_report(access: OwnerOnly, actor: ActorDep, brand_id: BrandId, report_id: ReportId) -> PushQueuedOut:
    """重新推送给客户（只给 owner，须已发布）：在后台推，结果写回报告的 push。没配渠道 409 NO_CHANNEL。"""
    r = _report_or_404(access, brand_id, report_id)
    if r.status != "published":
        raise Conflict("只有已发布的报告能推送", code="NOT_PUBLISHED")
    if not _dispatch_push(access.workspace_id, r.id, actor):
        raise Conflict("客户还没有配置推送渠道（在「交付与白标」页设置）", code="NO_CHANNEL")
    return PushQueuedOut(queued=True)


@router.post("/{report_id}/withdraw")
def withdraw_report(access: OwnerOnly, brand_id: BrandId, report_id: ReportId) -> ReportDetailOut:
    """撤回后客户看不到；回到「已审」，可以改稿（改了退回草稿）或再次发布。"""
    r = _report_or_404(access, brand_id, report_id)
    reports.withdraw(access.session, r, _actor(access))
    access.session.flush()
    return _detail(access, r)


@router.get("/{report_id}/download", response_class=Response)
def download_report(
    access: CanRead, actor: ActorDep, brand_id: BrandId, report_id: ReportId, format: Literal["pptx"] = "pptx"
) -> Response:
    """已发布的给存档的那一份；其余按当前稿现生成。PDF 由预览页的浏览器打印另存（口径 1）。
    算一次导出（G-05）：owner 不限，其余每个业务日有上限，超限 429 EXPORT_LIMIT。"""
    r = _report_or_404(access, brand_id, report_id)
    if not r.data_snapshot:
        raise Conflict("报告还没有起草完成", code="NOT_READY")
    exports.consume(actor, user_type=access.user.user_type, is_owner=access.user.is_owner, kind="report_pptx",
                    workspace_id=access.workspace_id, object_type="report", object_id=r.id)  # fmt: skip
    data = reports.stored_pptx(r) if r.status == "published" else reports.render_pptx(r)
    return Response(data, media_type=reports.PPTX_TYPE, headers=reports.download_headers(r))
