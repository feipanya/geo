"""/api/system 审计日志与导出限额（G-05，M5 第 6 批，仅 owner）。

审计日志只能追加（A-11），这里只读：按操作、账号、客户、时间筛选；导出 CSV 本身也算一次导出、写审计。
导出限额存 system_setting.export_limits：operator（运营、审核员）与 client（客户账号）每个业务日的次数，owner 不限。
"""

import csv
import io
import json
from datetime import date, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, Field

from app.api.deps import ActorDep, OwnerDep
from app.core.errors import Unprocessable
from app.core.timeutil import BIZ_TZ, biz_date
from app.services import audit, exports
from app.services.audit import Action

router = APIRouter(prefix="/api/system", tags=["system"])
MAX_DAYS = 366
MAX_EXPORT_ROWS = 10_000


class AuditItem(BaseModel):
    id: int
    occurred_at: datetime
    action: str
    user_email: str | None
    workspace_id: int | None
    workspace_name: str | None
    object_type: str | None
    object_id: str | None
    detail: dict[str, Any] | None
    ip: str | None


class AuditPage(BaseModel):
    total: int
    items: list[AuditItem]
    actions: list[str] = Field(description="可选的操作（筛选下拉框用）")


def _filters(start: date | None, end: date | None, action: str | None, email: str | None,
             workspace_id: int | None) -> audit.Filters:  # fmt: skip
    end = end or biz_date()
    start = start or end - timedelta(days=29)
    if start > end:
        raise Unprocessable("开始日期不能晚于结束日期", code="BAD_PERIOD")
    if (end - start).days + 1 > MAX_DAYS:
        raise Unprocessable(f"一次最多查 {MAX_DAYS} 天", code="PERIOD_TOO_LONG")
    return audit.Filters(start=start, end=end, action=action or None, email=(email or "").strip() or None,
                         workspace_id=workspace_id)  # fmt: skip


Start = Annotated[date | None, Query(description="业务日（北京时间），默认结束日往前 29 天")]
End = Annotated[date | None, Query(description="业务日（北京时间），默认今天")]


@router.get("/audit-logs")
def audit_logs(
    _owner: OwnerDep, start: Start = None, end: End = None, action: str | None = None, email: str | None = None,
    workspace_id: int | None = Query(default=None, ge=1), page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
) -> AuditPage:  # fmt: skip
    total, rows = audit.search(_filters(start, end, action, email, workspace_id), (page - 1) * page_size, page_size)
    names = audit.workspace_names({r.workspace_id for r in rows})
    return AuditPage(
        total=total,
        items=[AuditItem(id=r.id, occurred_at=r.occurred_at, action=r.action, user_email=r.user_email,
                         workspace_id=r.workspace_id, workspace_name=names.get(r.workspace_id),
                         object_type=r.object_type, object_id=r.object_id, detail=r.detail,
                         ip=str(r.ip) if r.ip else None) for r in rows],
        actions=[a.value for a in Action],
    )  # fmt: skip


@router.get("/audit-logs/export", response_class=Response)
def export_audit_logs(
    owner: OwnerDep, actor: ActorDep, start: Start = None, end: End = None, action: str | None = None,
    email: str | None = None, workspace_id: int | None = Query(default=None, ge=1),
) -> Response:  # fmt: skip
    """CSV（UTF-8 带 BOM，Excel 直接打开不乱码），最多 1 万行。本身算一次导出、写审计。"""
    f = _filters(start, end, action, email, workspace_id)
    total, rows = audit.search(f, 0, MAX_EXPORT_ROWS + 1)
    if total > MAX_EXPORT_ROWS:
        raise Unprocessable(f"共 {total} 条，超过一次导出的上限 {MAX_EXPORT_ROWS} 条，请缩小范围", code="TOO_MANY_ROWS")
    exports.consume(actor, user_type=owner.user_type, is_owner=owner.is_owner, kind="audit_csv",
                    object_type="audit_log", detail={"start": f.start.isoformat(), "end": f.end.isoformat(),
                                                     "rows": total})  # fmt: skip
    names = audit.workspace_names({r.workspace_id for r in rows})
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["时间（北京时间）", "操作", "账号", "客户 id", "客户", "对象类型", "对象 id", "详情", "IP"])
    for r in rows:
        w.writerow([r.occurred_at.astimezone(BIZ_TZ).strftime("%Y-%m-%d %H:%M:%S"), r.action, r.user_email or "",
                    r.workspace_id or "", names.get(r.workspace_id, ""), r.object_type or "", r.object_id or "",
                    "" if r.detail is None else json.dumps(r.detail, ensure_ascii=False, sort_keys=True),
                    str(r.ip) if r.ip else ""])  # fmt: skip
    name = f"audit-{f.start:%Y%m%d}-{f.end:%Y%m%d}.csv"
    return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"',
                             "Cache-Control": "private, no-store"})  # fmt: skip


class ExportLimits(BaseModel):
    operator: int = Field(ge=0, le=10_000, description="运营、审核员每个业务日的导出次数；0 = 不许导出")
    client: int = Field(ge=0, le=10_000, description="客户账号每个业务日的导出次数")


@router.get("/export-limits")
def get_export_limits(_owner: OwnerDep) -> ExportLimits:
    return ExportLimits(**exports.limits())


@router.put("/export-limits")
def put_export_limits(body: ExportLimits, _owner: OwnerDep, actor: ActorDep) -> ExportLimits:
    return ExportLimits(**exports.set_limits(actor, operator=body.operator, client=body.client))
