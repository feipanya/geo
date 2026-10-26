"""交付与白标（G-07，M5 第 4 批）：全局交付品牌 + 按客户覆盖，客户视图拿到的是解析后的结果。"""

import pytest
from sqlalchemy import select

from app.db.models import AuditLog
from app.db.session import system_session
from app.services import delivery, settings_store

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 32
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'


@pytest.fixture
def owner(make_user, login):
    return login(make_user([("owner", None)], mfa=True))


@pytest.fixture(autouse=True)
def _clean_global_brand():
    settings_store.delete(delivery.BRAND_KEY)
    yield
    settings_store.delete(delivery.BRAND_KEY)  # 共用一个库：全局交付品牌用完清掉


def _upload(client, url, headers, data, name="logo.png"):
    return client.post(url, headers=headers, files={"file": (name, data, "application/octet-stream")})


def test_neutral_until_set_then_global_then_override(client, make_workspace, make_user, login, owner):
    ws = make_workspace()
    cl = login(make_user([("client", ws)]))
    me = client.get("/api/client/me", headers=cl).json()
    assert me["delivery"] == {"name": delivery.NEUTRAL_NAME, "has_logo": False}
    assert client.get("/api/client/logo", headers=cl).status_code == 404

    assert client.put("/api/system/delivery-brand", headers=owner, json={"name": "星河咨询"}).status_code == 200
    page = _upload(client, "/api/system/delivery-brand/logo", owner, PNG).json()
    assert page["brand"] == {"name": "星河咨询", "has_logo": True}
    me = client.get("/api/client/me", headers=cl).json()
    assert me["delivery"] == {"name": "星河咨询", "has_logo": True}
    r = client.get("/api/client/logo", headers=cl)
    assert r.content == PNG and r.headers["content-type"] == "image/png"

    # 客户只换了名称：logo 仍用全局的
    client.put(f"/api/system/workspaces/{ws}/delivery", headers=owner, json={"display_name": "乐朋塔 × 星河"})
    me = client.get("/api/client/me", headers=cl).json()
    assert me["delivery"] == {"name": "乐朋塔 × 星河", "has_logo": True}
    assert client.get("/api/client/logo", headers=cl).content == PNG
    page = _upload(client, f"/api/system/workspaces/{ws}/delivery/logo", owner, WEBP, "c.webp").json()
    row = next(o for o in page["overrides"] if o["workspace_id"] == ws)
    assert row == {"workspace_id": ws, "workspace_name": row["workspace_name"], "display_name": "乐朋塔 × 星河",
                   "has_logo": True, "report_cycle": "off", "wecom": False, "feishu": False, "feishu_signed": False,
                   "push_emails": []}  # fmt: skip
    r = client.get("/api/client/logo", headers=cl)
    assert r.content == WEBP and r.headers["content-type"] == "image/webp"  # 客户自己的 logo 优先
    assert client.get(f"/api/system/delivery/logo?ws_id={ws}", headers=owner).content == WEBP
    assert client.get("/api/system/delivery/logo", headers=owner).content == PNG

    # 清掉覆盖：回到全局
    client.put(f"/api/system/workspaces/{ws}/delivery", headers=owner, json={"display_name": None})
    client.delete(f"/api/system/workspaces/{ws}/delivery/logo", headers=owner)
    assert client.get("/api/client/me", headers=cl).json()["delivery"]["name"] == "星河咨询"
    assert client.get("/api/client/logo", headers=cl).content == PNG  # 回落到全局
    assert client.get(f"/api/system/delivery/logo?ws_id={ws}", headers=owner).status_code == 404
    with system_session() as s:
        actions = set(s.scalars(select(AuditLog.object_type).where(AuditLog.action == "config_change")))
    assert {"delivery_brand", "delivery_setting"} <= actions


def test_logo_must_be_a_small_raster_image(client, make_workspace, owner):
    r = _upload(client, "/api/system/delivery-brand/logo", owner, SVG, "logo.png")  # 文件名骗不了：按文件头判断
    assert r.status_code == 422 and r.json()["code"] == "BAD_IMAGE"
    r = _upload(client, "/api/system/delivery-brand/logo", owner, PNG + b"\x00" * delivery.MAX_LOGO_BYTES)
    assert r.status_code == 422 and r.json()["code"] == "IMAGE_TOO_LARGE"
    assert client.put(f"/api/system/workspaces/{make_workspace() + 10_000}/delivery", headers=owner,
                      json={"display_name": "x"}).status_code == 404  # fmt: skip
