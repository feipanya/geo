"""客户端 · 复盘报告（G-02，《API 接口规范》§9）：只给已发布的报告。

返回标题、周期、数据截取时间、终稿正文与图表数据（全部来自起草时的快照）。不给模型初稿、下期计划素材、
模型输入、校验结果、模型与 prompt 版本、审阅人——这些只在管理端。图表数据的模型也在这里定义，
管理端的编辑页预览复用它，两边看到的是同一份东西。
"""

from datetime import date, datetime
from typing import Any, Literal

from fastapi import APIRouter, Path, Response
from pydantic import BaseModel
from sqlalchemy import select

from app.api.client.monitor import BrandQuery, ClientRate, _brand
from app.api.deps import ActorDep, ClientAccess, ClientDep
from app.core.errors import NotFound
from app.db.models import Report
from app.services import exports, reports

router = APIRouter(prefix="/api/client", tags=["client"])


class ClientReportPeriod(BaseModel):
    start: date
    end: date
    days: int = 0


class ClientReportPlatformName(BaseModel):
    code: str
    name: str


class ClientReportRate(ClientRate):
    label: str
    previous: ClientRate
    change_pp: float | None
    significant: bool  # 两期样本都够、且变化超出正常波动；不显著的应视为基本持平
    direction: Literal["up", "down"] | None
    reason: Literal["significant", "within_noise", "insufficient_samples", "no_data"]


class ClientReportRank(BaseModel):
    value: float | None
    previous: float | None
    n: int


class ClientReportMetrics(BaseModel):
    answers: int
    previous_answers: int
    incomplete: bool
    rates: dict[str, ClientReportRate]  # mention_rate / top1_rate / top3_rate / top10_rate / negative_rate
    avg_rank: ClientReportRank
    sentiment: dict[str, ClientRate]


class ClientReportPlatform(BaseModel):
    code: str
    name: str
    answers: int
    incomplete: bool
    mention_rate: ClientRate
    top3_rate: ClientRate
    negative_rate: ClientRate
    avg_rank: float | None


class ClientReportControl(ClientReportPlatform):
    previous_mention_rate: ClientRate
    change_pp: float | None


class ClientReportCompetitor(BaseModel):
    name: str
    kind: Literal["own", "competitor", "other"]
    appearance: ClientRate
    avg_rank: float | None
    top1: int
    top3: int


class ClientReportTrendPoint(BaseModel):
    run_date: date
    answers: int
    mention_rate: ClientRate
    rolling_mention_rate: ClientRate


class ClientReportAction(BaseModel):
    title: str | None
    url: str
    platform_type: str | None
    published: date


class ClientReportEffect(BaseModel):
    title: str | None
    url: str
    published: date
    before: ClientRate
    after: ClientRate
    observed_days: int
    change_pp: float | None
    control_change_pp: float | None
    net_change_pp: float | None  # 扣除对照组后的净变化
    confidence: Literal["high", "medium", "low"]
    reasons: list[str]


class ClientReportCited(BaseModel):
    title: str | None
    url: str
    referenced: int
    cited: int
    cited_with_mention: int


class ClientReportView(BaseModel):
    """报告里的图表与数据表（只读快照）。"""

    period: ClientReportPeriod
    previous_period: ClientReportPeriod
    platforms: list[ClientReportPlatformName]
    metrics: ClientReportMetrics
    by_platform: list[ClientReportPlatform]
    control: ClientReportControl | None
    competitors: list[ClientReportCompetitor]
    trend: list[ClientReportTrendPoint]
    breaks: list[date]  # 口径调整的日期：前后数值不宜直接比较
    actions: list[ClientReportAction]
    effects: list[ClientReportEffect]
    cited: list[ClientReportCited]


def report_view(snapshot: dict[str, Any] | None) -> ClientReportView | None:
    """逐个字段挑出来，不把快照整份透出去（快照里还有下期计划素材与模型输入）。"""
    if not snapshot:
        return None
    keys = ClientReportView.model_fields.keys()
    return ClientReportView.model_validate({k: snapshot[k] for k in keys if k in snapshot})


class ClientReportItem(BaseModel):
    id: int
    title: str
    period_start: date
    period_end: date
    published_at: datetime | None
    data_as_of: datetime | None


class ClientReportList(BaseModel):
    items: list[ClientReportItem]


class ClientReportDetail(ClientReportItem):
    content_md: str
    view: ClientReportView | None


def _item(r: Report) -> ClientReportItem:
    return ClientReportItem(id=r.id, title=r.title, period_start=r.period_start, period_end=r.period_end,
                            published_at=r.published_at, data_as_of=r.data_as_of)  # fmt: skip


def _published(access: ClientAccess, brand_id: int, report_id: int) -> Report:
    """未发布的、别的品牌的、别的客户的（RLS 读不到）一律 404。"""
    r = access.session.get(Report, report_id)
    if r is None or r.brand_id != brand_id or r.status != "published":
        raise NotFound()
    return r


@router.get("/reports")
def list_reports(access: ClientDep, brand_id: BrandQuery) -> ClientReportList:
    _brand(access, brand_id)
    rows = access.session.scalars(
        select(Report).where(Report.brand_id == brand_id, Report.status == "published")
        .order_by(Report.period_end.desc(), Report.id.desc())
    ).all()  # fmt: skip
    return ClientReportList(items=[_item(r) for r in rows])


@router.get("/reports/{report_id}")
def report_detail(access: ClientDep, brand_id: BrandQuery, report_id: int = Path(ge=1)) -> ClientReportDetail:
    _brand(access, brand_id)
    r = _published(access, brand_id, report_id)
    return ClientReportDetail(**_item(r).model_dump(), content_md=r.content_md or "",
                              view=report_view(r.data_snapshot))  # fmt: skip


@router.get("/reports/{report_id}/download", response_class=Response)
def download_report(access: ClientDep, actor: ActorDep, brand_id: BrandQuery, report_id: int = Path(ge=1)) -> Response:
    """发布时存下的那一份 PPTX（客户拿到的与发布时审过的一致）。算一次导出：每个业务日有上限，超限 429。"""
    _brand(access, brand_id)
    r = _published(access, brand_id, report_id)
    exports.consume(actor, user_type=access.user.user_type, is_owner=False, kind="report_pptx",
                    workspace_id=access.workspace_id, object_type="report", object_id=r.id)  # fmt: skip
    return Response(reports.stored_pptx(r), media_type=reports.PPTX_TYPE, headers=reports.download_headers(r))
