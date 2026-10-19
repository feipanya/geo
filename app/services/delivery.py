"""交付与白标（G-07，M5）：全局「交付品牌」+ 按客户覆盖。

- 全局交付品牌存 system_setting.delivery_brand（名称、logo 的存储 key）；按客户覆盖存 delivery_setting
- 客户视图、报告、图表导出都用 resolve() 的结果；都没设置时用中性名称，不出现系统名、数据供应商与模型名
- logo 只收 jpg / png / webp、≤ 1 MB，按文件头判断类型（不收 SVG：能带脚本）。对外不给存储地址：页面经鉴权接口读字节
  （开发环境的本地存储没有可访问的地址，M4 配图同一个坑），报告生成时在服务端直接读
- 全部改动写审计日志
"""

import hashlib
from dataclasses import dataclass

from sqlalchemy import select

from app.core.errors import NotFound, Unprocessable
from app.core.images import sniff
from app.core.storage import get_storage
from app.core.timeutil import utcnow
from app.db.models import DeliverySetting, Workspace
from app.db.session import system_session
from app.services import settings_store
from app.services.audit import Action, Actor, record

BRAND_KEY = "delivery_brand"  # {"name": ..., "logo_key": ...}
NEUTRAL_NAME = "AI 搜索可见度"
MAX_LOGO_BYTES = 1 << 20


@dataclass(frozen=True)
class Delivery:
    name: str
    logo_key: str | None
    customized: bool  # 有没有设置过（全局或按客户）；没设置时 name 是中性名称


@dataclass(frozen=True)
class Override:
    workspace_id: int
    workspace_name: str
    display_name: str | None
    logo_key: str | None


def brand() -> dict[str, str | None]:
    value = settings_store.get(BRAND_KEY) or {}
    return {"name": value.get("name"), "logo_key": value.get("logo_key")}


def resolve(workspace_id: int) -> Delivery:
    """客户覆盖优先，其次全局，最后中性名称。名称与 logo 分别取，客户只换了 logo 时名称仍用全局的。"""
    with system_session() as s:
        row = s.get(DeliverySetting, workspace_id)
        own_name, own_logo = (row.display_name, row.logo_oss_key) if row else (None, None)
    g = brand()
    name = own_name or g["name"]
    return Delivery(name=name or NEUTRAL_NAME, logo_key=own_logo or g["logo_key"], customized=bool(name))


_LOGO_TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}


def read_logo(key: str) -> tuple[bytes, str]:
    return get_storage().read(key), _LOGO_TYPES.get(key.rsplit(".", 1)[-1], "application/octet-stream")


def logo_key(workspace_id: int | None) -> str | None:
    """owner 预览用：workspace_id 为空 = 全局 logo，否则该客户自己的覆盖（不回落到全局）。"""
    if workspace_id is None:
        return brand()["logo_key"]
    with system_session() as s:
        row = s.get(DeliverySetting, workspace_id)
        return row.logo_oss_key if row else None


def overrides() -> list[Override]:
    with system_session() as s:
        rows = s.execute(
            select(Workspace.id, Workspace.name, DeliverySetting.display_name, DeliverySetting.logo_oss_key)
            .outerjoin(DeliverySetting, DeliverySetting.workspace_id == Workspace.id)
            .where(Workspace.deleted_at.is_(None), Workspace.status != "archived")
            .order_by(Workspace.id)
        ).all()
    return [Override(*r) for r in rows]


def _store_logo(prefix: str, data: bytes) -> str:
    if len(data) > MAX_LOGO_BYTES:
        raise Unprocessable("logo 不能超过 1 MB", code="IMAGE_TOO_LARGE")
    kind = sniff(data)
    if kind is None:
        raise Unprocessable("logo 只支持 jpg、png、webp", code="BAD_IMAGE")
    ext, content_type = kind
    key = f"delivery/{prefix}/{hashlib.sha256(data).hexdigest()[:16]}.{ext}"
    get_storage().put(key, data, content_type)
    return key


def set_brand(actor: Actor, *, name: str | None = None, logo: bytes | None = None, clear_logo: bool = False) -> None:
    value = {**brand()}
    if name is not None:
        value["name"] = name.strip() or None
    if logo is not None:
        value["logo_key"] = _store_logo("global", logo)
    if clear_logo:
        value["logo_key"] = None
    settings_store.put(BRAND_KEY, value, "全局交付品牌（客户视图、报告、图表导出用；按客户可覆盖）")
    record(Action.CONFIG_CHANGE, actor, object_type="delivery_brand", object_id="global",
           detail={"name": value["name"], "logo": bool(value["logo_key"])})  # fmt: skip


def set_workspace(
    workspace_id: int, actor: Actor, *, display_name: str | None = None, logo: bytes | None = None,
    clear_logo: bool = False,
) -> None:  # fmt: skip
    """display_name：None = 不改，空串 = 清掉（沿用全局）。"""
    key = _store_logo(f"ws-{workspace_id}", logo) if logo is not None else None
    with system_session() as s, s.begin():
        ws = s.get(Workspace, workspace_id)
        if ws is None or ws.deleted_at is not None:
            raise NotFound("客户不存在")
        row = s.get(DeliverySetting, workspace_id)
        if row is None:
            row = DeliverySetting(workspace_id=workspace_id)
            s.add(row)
        if display_name is not None:
            row.display_name = display_name.strip() or None
        if key is not None:
            row.logo_oss_key = key
        if clear_logo:
            row.logo_oss_key = None
        row.updated_by, row.updated_at = actor.user_id, utcnow()
        detail = {"display_name": row.display_name, "logo": bool(row.logo_oss_key)}
    record(Action.CONFIG_CHANGE, actor, workspace_id=workspace_id, object_type="delivery_setting",
           object_id=workspace_id, detail=detail)  # fmt: skip
