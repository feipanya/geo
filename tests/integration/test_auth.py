"""A-04 – A-07、A-11：认证流程与审计留痕。"""

import pyotp
from sqlalchemy import select

from app.db.models import AuditLog
from app.db.session import system_session
from app.services import auth


def _audit_actions(user_id: int) -> list[str]:
    with system_session() as s, s.begin():
        return list(s.scalars(select(AuditLog.action).where(AuditLog.user_id == user_id).order_by(AuditLog.id)))


def test_login_me_logout(client, make_workspace, make_user, login):
    ws = make_workspace()
    user = make_user([("operator", ws)])
    headers = login(user)
    me = client.get("/api/auth/me", headers=headers).json()
    assert me["email"] == user.email and me["workspaces"] == [{"workspace_id": ws, "roles": ["operator"]}]
    assert client.post("/api/auth/logout", headers=headers).status_code == 204
    assert client.get("/api/auth/me", headers=headers).status_code == 401  # 会话已吊销
    assert _audit_actions(user.id)[-2:] == ["login", "logout"]


def test_lockout_after_five_failures(client, make_workspace, make_user):
    user = make_user([("operator", make_workspace())])
    for _ in range(4):
        r = client.post("/api/auth/login", json={"email": user.email, "password": "wrong-password"})
        assert r.status_code == 401
    r = client.post("/api/auth/login", json={"email": user.email, "password": "wrong-password"})
    assert r.status_code == 401
    # 第 5 次失败后锁定：正确密码也进不去
    r = client.post("/api/auth/login", json={"email": user.email, "password": user.password})
    assert r.status_code == 429 and r.json()["code"] == "ACCOUNT_LOCKED"
    assert "account_locked" in _audit_actions(user.id)


def test_unknown_email_gives_same_error(client):
    r = client.post("/api/auth/login", json={"email": "nobody@example.com", "password": "whatever"})
    assert r.status_code == 401 and r.json()["code"] == "INVALID_CREDENTIALS"


def test_owner_must_bind_mfa_then_logs_in(client, make_user):
    owner = make_user([("owner", None)])
    r = client.post("/api/auth/login", json={"email": owner.email, "password": owner.password})
    assert r.status_code == 403 and r.json()["code"] == "MFA_SETUP_REQUIRED"
    setup_token = r.json()["detail"]["setup_token"]

    secret = client.post("/api/auth/mfa/setup", json={"setup_token": setup_token}).json()["secret"]
    r = client.post("/api/auth/mfa/verify", json={"setup_token": setup_token, "code": pyotp.TOTP(secret).now()})
    assert r.status_code == 200
    body = r.json()
    assert len(body["recovery_codes"]) == 10 and body["access_token"]
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {body['access_token']}"}).json()["is_owner"]

    # 之后登录必须带 MFA
    r = client.post("/api/auth/login", json={"email": owner.email, "password": owner.password})
    assert r.status_code == 401 and r.json()["code"] == "MFA_REQUIRED"
    r = client.post(
        "/api/auth/login", json={"email": owner.email, "password": owner.password, "mfa_code": pyotp.TOTP(secret).now()}
    )
    assert r.status_code == 200

    # 恢复码只能用一次
    code = body["recovery_codes"][0]
    ok = client.post("/api/auth/login", json={"email": owner.email, "password": owner.password, "recovery_code": code})
    again = client.post(
        "/api/auth/login", json={"email": owner.email, "password": owner.password, "recovery_code": code}
    )
    assert ok.status_code == 200 and again.status_code == 401
    assert {"mfa_enabled", "recovery_code_used", "login"} <= set(_audit_actions(owner.id))


def test_refresh_rotates_token(client, make_workspace, make_user, login):
    user = make_user([("reviewer", make_workspace())])
    login(user)
    first = client.cookies.get("geo_refresh")
    r = client.post("/api/auth/refresh")
    assert r.status_code == 200
    second = client.cookies.get("geo_refresh")
    assert second and second != first
    # 旧 refresh token 已失效。先清空再放回旧的：只追加一个同名 cookie 时罐子里新旧两个都会发出去，
    # 服务端读到哪个取决于测试客户端排列 Cookie 头的顺序（starlette 1.10 起与之前相反）
    client.cookies.clear()
    client.cookies.set("geo_refresh", first, path="/api/auth")
    assert client.post("/api/auth/refresh").status_code == 401


def test_forced_logout_takes_effect_immediately(client, make_workspace, make_user, login):
    owner = make_user([("owner", None)], mfa=True)
    victim = make_user([("operator", make_workspace())])
    victim_headers = login(victim)
    assert client.get("/api/auth/me", headers=victim_headers).status_code == 200
    r = client.post(f"/api/system/users/{victim.id}/sessions/revoke", headers=login(owner))
    assert r.status_code == 200 and r.json()["revoked"] >= 1
    assert client.get("/api/auth/me", headers=victim_headers).status_code == 401


def test_invitation_flow_and_existing_account_protection(client, make_workspace, make_user, login):
    ws = make_workspace()
    owner = make_user([("owner", None)], mfa=True)
    owner_headers = login(owner)
    email = "new-client@example.com"
    r = client.post(
        "/api/system/invitations", headers=owner_headers, json={"email": email, "role": "client", "workspace_id": ws}
    )
    assert r.status_code == 201
    token = r.json()["token"]
    assert client.post("/api/auth/invitation/accept", json={"token": token, "password": "short"}).status_code == 422
    assert (
        client.post("/api/auth/invitation/accept", json={"token": token, "password": "a-long-password"}).status_code
        == 204
    )
    # 一次性：同一链接不能再用
    assert (
        client.post("/api/auth/invitation/accept", json={"token": token, "password": "a-long-password"}).status_code
        == 422
    )
    r = client.post("/api/auth/login", json={"email": email, "password": "a-long-password"})
    assert r.status_code == 200

    # 已有账号接受新邀请：必须输入原密码，邀请不能被用来改别人的密码
    # （客户账号只能绑一个客户，所以对同一个客户重发邀请；绑第二个客户的情形见 test_users.py）
    token2 = client.post(
        "/api/system/invitations", headers=owner_headers, json={"email": email, "role": "client", "workspace_id": ws}
    ).json()["token"]
    r = client.post("/api/auth/invitation/accept", json={"token": token2, "password": "attacker-password"})
    assert r.status_code == 401
    assert (
        client.post("/api/auth/invitation/accept", json={"token": token2, "password": "a-long-password"}).status_code
        == 204
    )


def test_owner_invitation_must_be_global(client, make_workspace, make_user, login):
    owner = make_user([("owner", None)], mfa=True)
    r = client.post(
        "/api/system/invitations",
        headers=login(owner),
        json={"email": "x@example.com", "role": "owner", "workspace_id": make_workspace()},
    )
    assert r.status_code == 422


def test_non_owner_cannot_use_system_api(client, make_workspace, make_user, login):
    operator = make_user([("operator", make_workspace())])
    r = client.post(
        "/api/system/invitations",
        headers=login(operator),
        json={"email": "x@example.com", "role": "client", "workspace_id": 1},
    )
    assert r.status_code == 403


def test_cli_reset_mfa_revokes_sessions(client, make_user, login):
    owner = make_user([("owner", None)], mfa=True)
    headers = login(owner)
    auth.reset_mfa(owner.email)
    assert client.get("/api/auth/me", headers=headers).status_code == 401
    r = client.post("/api/auth/login", json={"email": owner.email, "password": owner.password})
    assert r.json()["code"] == "MFA_SETUP_REQUIRED"  # 下次登录强制重新绑定


def test_password_change_revokes_other_sessions(client, make_workspace, make_user, login):
    user = make_user([("reviewer", make_workspace())])
    other = login(user)
    current = login(user)
    r = client.post(
        "/api/auth/password/change",
        headers=current,
        json={"old_password": user.password, "new_password": "brand-new-password"},
    )
    assert r.status_code == 204
    assert client.get("/api/auth/me", headers=current).status_code == 200
    assert client.get("/api/auth/me", headers=other).status_code == 401
