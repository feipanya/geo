"""交付与白标（G-07，M5）：全局「交付品牌」+ 按客户覆盖。

- 全局交付品牌存 system_setting.delivery_brand（名称、logo 的存储 key）；按客户覆盖存 delivery_setting
- 客户视图、报告、图表导出都用 resolve() 的结果；都没设置时用中性名称，不出现系统名、数据供应商与模型名
- logo 只收 jpg / png / webp、≤ 1 MB，按文件头判断类型（不收 SVG：能带脚本）。对外不给存储地址：页面经鉴权接口读字节
  （开发环境的本地存储没有可访问的地址，M4 配图同一个坑），报告生成时在服务端直接读
- 客户推送渠道（G-06）：企业微信 / 飞书群机器人与收件邮箱。地址本身就是凭据（拿到就能往客户群里发消息）：
  加密后存（与 MFA 密钥同一套机制），接口只返回「已配置」；只收两家官方域名的 https 地址，服务端不往任意地址发请求
- 全部改动写审计日志（不记地址与密钥）
"""

import hashlib
import re
from dataclasses import dataclass, field

from sqlalchemy import select

from app.core.errors import NotFound, Unprocessable
from app.core.images import sniff
from app.core.storage import get_storage
from app.core.timeutil import utcnow
from app.db.models import DeliverySetting, Workspace
from app.db.session import system_session
from app.services import security, settings_store
from app.services.audit import Action, Actor, record

BRAND_KEY = "delivery_brand"  # {"name": ..., "logo_key": ...}
NEUTRAL_NAME = "AI 搜索可见度"
MAX_LOGO_BYTES = 1 << 20
CYCLES = ("off", "weekly", "monthly")
WEBHOOK_HOSTS = {
    "wecom": ("https://qyapi.weixin.qq.com/",),
    "feishu": ("https://open.feishu.cn/", "https://open.larksuite.com/"),
}
MAX_PUSH_EMAILS = 10
_EMAIL = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$")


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
    report_cycle: str = "off"
    wecom: bool = False  # 只说配没配，不给地址
    feishu: bool = False
    feishu_signed: bool = False
    push_emails: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class PushTargets:
    """解密后的推送目标：只在服务端推送时用，不出接口、不进日志。"""

    wecom: str | None
    feishu: str | None
    feishu_secret: str | None
    emails: list[str]

    def any(self) -> bool:
        return bool(self.wecom or self.feishu or self.emails)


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
            select(Workspace.id, Workspace.name, DeliverySetting)
            .outerjoin(DeliverySetting, DeliverySetting.workspace_id == Workspace.id)
            .where(Workspace.deleted_at.is_(None), Workspace.status != "archived")
            .order_by(Workspace.id)
        ).all()
    out = []
    for ws_id, name, row in rows:
        if row is None:
            out.append(Override(ws_id, name, None, None))
            continue
        out.append(Override(
            ws_id, name, row.display_name, row.logo_oss_key, report_cycle=row.report_cycle,
            wecom=bool(row.wecom_webhook_enc), feishu=bool(row.feishu_webhook_enc),
            feishu_signed=bool(row.feishu_secret_enc), push_emails=list(row.push_emails or []),
        ))  # fmt: skip
    return out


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


# ---- 客户推送渠道（G-06） ----------------------------------------------------------------------


def check_webhook(kind: str, url: str) -> str:
    url = url.strip()
    if not url.startswith(WEBHOOK_HOSTS[kind]) or any(c.isspace() for c in url):
        label, hosts = "企业微信" if kind == "wecom" else "飞书", "、".join(WEBHOOK_HOSTS[kind])
        raise Unprocessable(f"{label}机器人地址应以 {hosts} 开头", code="BAD_WEBHOOK")
    return url


def check_emails(emails: list[str]) -> list[str]:
    cleaned = list(dict.fromkeys(e.strip() for e in emails if e.strip()))
    if len(cleaned) > MAX_PUSH_EMAILS:
        raise Unprocessable(f"收件邮箱最多 {MAX_PUSH_EMAILS} 个", code="TOO_MANY_EMAILS")
    if bad := [e for e in cleaned if not _EMAIL.match(e)]:
        raise Unprocessable(f"邮箱格式不对：{'、'.join(bad)}", code="BAD_EMAIL")
    return cleaned


def _secret(value: str | None, current: str | None) -> str | None:
    """None = 不改；空串 = 清掉；其余加密后存。"""
    if value is None:
        return current
    return security.encrypt_secret(value) if value else None


def set_push(
    workspace_id: int, actor: Actor, *, report_cycle: str | None = None, emails: list[str] | None = None,
    wecom: str | None = None, feishu: str | None = None, feishu_secret: str | None = None,
) -> None:  # fmt: skip
    """推送渠道与报告周期。地址与密钥：None = 不改，空串 = 清掉。审计只记「配没配」。"""
    if report_cycle is not None and report_cycle not in CYCLES:
        raise Unprocessable("报告周期只能是 off / weekly / monthly", code="BAD_CYCLE")
    wecom = check_webhook("wecom", wecom) if wecom else wecom
    feishu = check_webhook("feishu", feishu) if feishu else feishu
    emails = check_emails(emails) if emails is not None else None
    with system_session() as s, s.begin():
        ws = s.get(Workspace, workspace_id)
        if ws is None or ws.deleted_at is not None:
            raise NotFound("客户不存在")
        row = s.get(DeliverySetting, workspace_id)
        if row is None:
            row = DeliverySetting(workspace_id=workspace_id, report_cycle="off")
            s.add(row)
        if report_cycle is not None:
            row.report_cycle = report_cycle
        if emails is not None:
            row.push_emails = emails or None
        row.wecom_webhook_enc = _secret(wecom, row.wecom_webhook_enc)
        row.feishu_webhook_enc = _secret(feishu, row.feishu_webhook_enc)
        row.feishu_secret_enc = _secret(feishu_secret, row.feishu_secret_enc)
        row.updated_by, row.updated_at = actor.user_id, utcnow()
        detail = {"report_cycle": row.report_cycle, "wecom": bool(row.wecom_webhook_enc),
                  "feishu": bool(row.feishu_webhook_enc), "feishu_signed": bool(row.feishu_secret_enc),
                  "emails": len(row.push_emails or [])}  # fmt: skip
    record(Action.CONFIG_CHANGE, actor, workspace_id=workspace_id, object_type="delivery_push",
           object_id=workspace_id, detail=detail)  # fmt: skip


def ensure_workspace(workspace_id: int) -> None:
    with system_session() as s:
        ws = s.get(Workspace, workspace_id)
        if ws is None or ws.deleted_at is not None:
            raise NotFound("客户不存在")


def push_targets(workspace_id: int) -> PushTargets:
    with system_session() as s:
        row = s.get(DeliverySetting, workspace_id)
        if row is None:
            return PushTargets(None, None, None, [])
        dec = lambda enc: security.decrypt_secret(enc) if enc else None  # noqa: E731
        return PushTargets(dec(row.wecom_webhook_enc), dec(row.feishu_webhook_enc), dec(row.feishu_secret_enc),
                           list(row.push_emails or []))  # fmt: skip


def report_cycles() -> dict[int, str]:
    """开了定时起草的客户：{workspace_id: weekly / monthly}。"""
    with system_session() as s:
        return dict(s.execute(
            select(DeliverySetting.workspace_id, DeliverySetting.report_cycle)
            .where(DeliverySetting.report_cycle != "off")
        ).all())  # fmt: skip
