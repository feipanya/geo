"""/api/system 交付与白标（G-07，M5，仅 owner）：全局交付品牌 + 按客户覆盖。每个写操作都返回整页数据，前端不再补请求。

路径参数叫 ws_id（/api/admin 下的 workspace_id 是「按客户作用域」的约定，越权测试按它枚举）。
"""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, File, Path, Query, Response, UploadFile
from pydantic import BaseModel, Field

from app.api.deps import ActorDep, OwnerDep
from app.core.errors import NotFound
from app.services import delivery, report_push

router = APIRouter(prefix="/api/system", tags=["system"])
WsId = Annotated[int, Path(ge=1)]
Logo = Annotated[UploadFile, File(description="jpg / png / webp，不超过 1 MB")]


class DeliveryBrandOut(BaseModel):
    name: str | None
    has_logo: bool  # 图片经 GET /api/system/delivery/logo 读取


class DeliveryOverrideOut(BaseModel):
    workspace_id: int
    workspace_name: str
    display_name: str | None
    has_logo: bool  # 这个客户自己的 logo（不含回落到全局的）
    report_cycle: Literal["off", "weekly", "monthly"]  # 按周期自动起草复盘报告（G-06），只起草不发布
    wecom: bool  # 推送渠道只说配没配，不回显地址与密钥（地址本身就是凭据）
    feishu: bool
    feishu_signed: bool
    push_emails: list[str]


class DeliveryPageOut(BaseModel):
    brand: DeliveryBrandOut
    neutral_name: str  # 全局与客户都没设置时，客户看到的名称
    overrides: list[DeliveryOverrideOut]


def _page() -> DeliveryPageOut:
    g = delivery.brand()
    return DeliveryPageOut(
        brand=DeliveryBrandOut(name=g["name"], has_logo=bool(g["logo_key"])),
        neutral_name=delivery.NEUTRAL_NAME,
        overrides=[
            DeliveryOverrideOut(workspace_id=o.workspace_id, workspace_name=o.workspace_name,
                                display_name=o.display_name, has_logo=bool(o.logo_key), report_cycle=o.report_cycle,
                                wecom=o.wecom, feishu=o.feishu, feishu_signed=o.feishu_signed,
                                push_emails=o.push_emails)
            for o in delivery.overrides()
        ],
    )  # fmt: skip


def _read(file: UploadFile) -> bytes:
    return file.file.read(delivery.MAX_LOGO_BYTES + 1)


@router.get("/delivery")
def delivery_page(_owner: OwnerDep) -> DeliveryPageOut:
    return _page()


@router.get("/delivery/logo", response_class=Response)
def delivery_logo(_owner: OwnerDep, ws_id: int | None = Query(default=None, ge=1)) -> Response:
    """logo 图片（鉴权后读取）：不给存储地址，开发环境的本地存储没有可访问的地址。不传 ws_id = 全局 logo。"""
    key = delivery.logo_key(ws_id)
    if key is None:
        raise NotFound()
    data, content_type = delivery.read_logo(key)
    return Response(data, media_type=content_type, headers={"Cache-Control": "private, no-store"})


class DeliveryBrandIn(BaseModel):
    name: str = Field(max_length=40, description="空串 = 不设置，客户看到中性名称")


@router.put("/delivery-brand")
def set_delivery_brand(body: DeliveryBrandIn, _owner: OwnerDep, actor: ActorDep) -> DeliveryPageOut:
    delivery.set_brand(actor, name=body.name)
    return _page()


@router.post("/delivery-brand/logo")
def upload_delivery_logo(file: Logo, _owner: OwnerDep, actor: ActorDep) -> DeliveryPageOut:
    delivery.set_brand(actor, logo=_read(file))
    return _page()


@router.delete("/delivery-brand/logo")
def remove_delivery_logo(_owner: OwnerDep, actor: ActorDep) -> DeliveryPageOut:
    delivery.set_brand(actor, clear_logo=True)
    return _page()


class WorkspaceDeliveryIn(BaseModel):
    display_name: str | None = Field(default=None, max_length=40, description="null 或空串 = 沿用全局")


@router.put("/workspaces/{ws_id}/delivery")
def set_workspace_delivery(
    body: WorkspaceDeliveryIn, _owner: OwnerDep, actor: ActorDep, ws_id: WsId
) -> DeliveryPageOut:
    delivery.set_workspace(ws_id, actor, display_name=body.display_name or "")
    return _page()


@router.post("/workspaces/{ws_id}/delivery/logo")
def upload_workspace_logo(file: Logo, _owner: OwnerDep, actor: ActorDep, ws_id: WsId) -> DeliveryPageOut:
    delivery.set_workspace(ws_id, actor, logo=_read(file))
    return _page()


@router.delete("/workspaces/{ws_id}/delivery/logo")
def remove_workspace_logo(_owner: OwnerDep, actor: ActorDep, ws_id: WsId) -> DeliveryPageOut:
    delivery.set_workspace(ws_id, actor, clear_logo=True)
    return _page()


# ---- 报告周期与客户推送渠道（G-06） --------------------------------------------------------------


class DeliveryPushIn(BaseModel):
    """地址与密钥：不传 = 不改，空串 = 清掉。地址只收企业微信、飞书官方域名的 https 地址。"""

    report_cycle: Literal["off", "weekly", "monthly"] | None = None
    push_emails: list[str] | None = Field(default=None, max_length=10)
    wecom_webhook: str | None = Field(default=None, max_length=500)
    feishu_webhook: str | None = Field(default=None, max_length=500)
    feishu_secret: str | None = Field(default=None, max_length=200)


@router.put("/workspaces/{ws_id}/delivery/push")
def set_workspace_push(body: DeliveryPushIn, _owner: OwnerDep, actor: ActorDep, ws_id: WsId) -> DeliveryPageOut:
    delivery.set_push(
        ws_id, actor, report_cycle=body.report_cycle, emails=body.push_emails, wecom=body.wecom_webhook,
        feishu=body.feishu_webhook, feishu_secret=body.feishu_secret,
    )  # fmt: skip
    return _page()


class PushChannelResultOut(BaseModel):
    ok: bool | None = None
    status: int | None = None
    errcode: Any = None  # 企业微信 errcode / 飞书 code；HTTP 200 也可能失败，以它为准
    errmsg: str | None = None
    error: str | None = None
    recipients: int | None = None


@router.post("/workspaces/{ws_id}/delivery/push-test")
def test_workspace_push(_owner: OwnerDep, actor: ActorDep, ws_id: WsId) -> dict[str, PushChannelResultOut]:
    """往这个客户已配置的渠道各发一条测试消息（发到客户的群里：确认过再点），返回各渠道结果与错误码。"""
    delivery.ensure_workspace(ws_id)
    return {k: PushChannelResultOut(**v) for k, v in report_push.send_test(ws_id, actor).items()}
