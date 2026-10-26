"""用户与权限（H-05，M5 第 1 批）：账号类型不互转、一个客户账号只绑一个客户、邀请可撤销、停用即下线、角色增删。"""

import pytest
from sqlalchemy import select

from app.db.models import AuditLog
from app.db.session import system_session


@pytest.fixture
def owner_headers(make_user, login):
    return login(make_user([("owner", None)], mfa=True))


def _invite(client, headers, email, role, ws):
    return client.post(
        "/api/system/invitations", headers=headers, json={"email": email, "role": role, "workspace_id": ws}
    )


def _accept(client, token, password="a-long-password"):
    return client.post("/api/auth/invitation/accept", json={"token": token, "password": password})


def test_account_type_never_flips(client, make_workspace, make_user, owner_headers):
    ws = make_workspace()
    operator = make_user([("operator", ws)])
    customer = make_user([("client", ws)])
    r = _invite(client, owner_headers, operator.email, "client", ws)
    assert r.status_code == 409 and r.json()["code"] == "USER_TYPE_MISMATCH"
    r = _invite(client, owner_headers, customer.email, "reviewer", ws)
    assert r.status_code == 409 and r.json()["code"] == "USER_TYPE_MISMATCH"

    # 接受时再校验一次：两封邀请都在账号产生之前发出，先接受的那封决定了账号类型
    email = "both-ways@example.com"
    client_token = _invite(client, owner_headers, email, "client", ws).json()["token"]
    operator_token = _invite(client, owner_headers, email, "operator", ws).json()["token"]
    assert _accept(client, operator_token).status_code == 204
    r = _accept(client, client_token)
    assert r.status_code == 409 and r.json()["code"] == "USER_TYPE_MISMATCH"


def test_client_account_binds_one_workspace(client, make_workspace, make_user, owner_headers):
    ws1, ws2 = make_workspace(), make_workspace()
    customer = make_user([("client", ws1)])
    r = _invite(client, owner_headers, customer.email, "client", ws2)
    assert r.status_code == 409 and r.json()["code"] == "CLIENT_ALREADY_BOUND"

    email = "two-clients@example.com"
    t1 = _invite(client, owner_headers, email, "client", ws1).json()["token"]
    t2 = _invite(client, owner_headers, email, "client", ws2).json()["token"]
    assert _accept(client, t1).status_code == 204
    r = _accept(client, t2, "a-long-password")
    assert r.status_code == 409 and r.json()["code"] == "CLIENT_ALREADY_BOUND"


def test_reinvite_supersedes_and_revoke_kills_link(client, make_workspace, owner_headers):
    ws = make_workspace()
    email = "reinvite@example.com"
    old = _invite(client, owner_headers, email, "reviewer", ws).json()["token"]
    new = _invite(client, owner_headers, email, "reviewer", ws).json()["token"]
    assert _accept(client, old).json()["code"] == "INVITATION_INVALID"  # 重发后旧链接作废

    pending = client.get("/api/system/invitations", headers=owner_headers).json()
    mine = [i for i in pending if i["email"] == email]
    assert len(mine) == 1 and mine[0]["workspace_id"] == ws and mine[0]["role"] == "reviewer"
    assert client.delete(f"/api/system/invitations/{mine[0]['id']}", headers=owner_headers).status_code == 204
    assert _accept(client, new).json()["code"] == "INVITATION_INVALID"  # 撤销后立即失效
    assert all(i["email"] != email for i in client.get("/api/system/invitations", headers=owner_headers).json())

    accepted = _invite(client, owner_headers, "accepted@example.com", "reviewer", ws).json()["token"]
    assert _accept(client, accepted).status_code == 204
    inv_id = max(i.id for i in _invitations("accepted@example.com"))  # 已接受的不在待接受列表里，直接按库里的 id 撤销
    r = client.delete(f"/api/system/invitations/{inv_id}", headers=owner_headers)
    assert r.status_code == 409 and r.json()["code"] == "INVITATION_ACCEPTED"


def _invitations(email):
    from app.db.models import Invitation

    with system_session() as s:
        return list(s.scalars(select(Invitation).where(Invitation.email == email)))


def test_users_listed_by_type(client, make_workspace, make_user, owner_headers):
    ws = make_workspace()
    internal = make_user([("operator", ws)])
    customer = make_user([("client", ws)])
    inside = client.get("/api/system/users?type=internal", headers=owner_headers).json()
    outside = client.get("/api/system/users?type=client", headers=owner_headers).json()
    assert internal.id in {u["id"] for u in inside} and customer.id not in {u["id"] for u in inside}
    assert customer.id in {u["id"] for u in outside} and internal.id not in {u["id"] for u in outside}
    row = next(u for u in outside if u["id"] == customer.id)
    assert row["roles"] == [{"id": row["roles"][0]["id"], "role": "client", "workspace_id": ws,
                             "workspace_name": row["roles"][0]["workspace_name"]}]  # fmt: skip


def test_disable_logs_out_and_cannot_disable_self(client, make_workspace, make_user, login, owner_headers):
    ws = make_workspace()
    victim = make_user([("operator", ws)])
    victim_headers = login(victim)
    assert client.get("/api/auth/me", headers=victim_headers).status_code == 200
    r = client.patch(f"/api/system/users/{victim.id}", headers=owner_headers, json={"is_active": False})
    assert r.status_code == 200 and r.json()["is_active"] is False and r.json()["active_sessions"] == 0
    assert client.get("/api/auth/me", headers=victim_headers).status_code == 401
    assert client.post("/api/auth/login", json={"email": victim.email, "password": victim.password}).status_code == 401
    r = client.patch(f"/api/system/users/{victim.id}", headers=owner_headers, json={"is_active": True})
    assert r.json()["is_active"] is True
    assert client.post("/api/auth/login", json={"email": victim.email, "password": victim.password}).status_code == 200

    me = client.get("/api/auth/me", headers=owner_headers).json()
    r = client.patch(f"/api/system/users/{me['id']}", headers=owner_headers, json={"is_active": False})
    assert r.status_code == 409 and r.json()["code"] == "SELF_DISABLE"


def test_roles_take_effect_on_next_request(client, make_workspace, make_user, login, owner_headers):
    ws, other = make_workspace(), make_workspace()
    user = make_user([("reviewer", ws)])
    headers = login(user)
    assert client.get(f"/api/admin/workspaces/{other}/brands", headers=headers).status_code == 404

    r = client.post(f"/api/system/users/{user.id}/roles", headers=owner_headers,
                    json={"workspace_id": other, "role": "operator"})  # fmt: skip
    assert r.status_code == 201
    role_id = next(x["id"] for x in r.json()["roles"] if x["workspace_id"] == other)
    assert client.get(f"/api/admin/workspaces/{other}/brands", headers=headers).status_code == 200
    r = client.post(f"/api/system/users/{user.id}/roles", headers=owner_headers,
                    json={"workspace_id": other, "role": "operator"})  # fmt: skip
    assert r.status_code == 409 and r.json()["code"] == "ROLE_EXISTS"

    assert client.delete(f"/api/system/users/{user.id}/roles/{role_id}", headers=owner_headers).status_code == 200
    assert client.get(f"/api/admin/workspaces/{other}/brands", headers=headers).status_code == 404

    with system_session() as s:
        ops = [
            a.detail["op"]
            for a in s.scalars(
                select(AuditLog).where(AuditLog.action == "permission_change", AuditLog.object_id == str(user.id))
            )
        ]
    assert ops.count("add_role") == 1 and ops.count("remove_role") == 1


def test_role_rules(client, make_workspace, make_user, login, owner_headers):
    ws = make_workspace()
    customer = make_user([("client", ws)])
    owner2 = make_user([("owner", None)], mfa=True)
    r = client.post(f"/api/system/users/{customer.id}/roles", headers=owner_headers,
                    json={"workspace_id": ws, "role": "reviewer"})  # fmt: skip
    assert r.status_code == 409 and r.json()["code"] == "USER_TYPE_MISMATCH"
    r = client.post(f"/api/system/users/{owner2.id}/roles", headers=owner_headers,
                    json={"workspace_id": ws, "role": "reviewer"})  # fmt: skip
    assert r.status_code == 409 and r.json()["code"] == "ALREADY_OWNER"
    r = client.post(f"/api/system/users/{customer.id}/roles", headers=owner_headers,
                    json={"workspace_id": ws, "role": "owner"})  # fmt: skip
    assert r.status_code in (400, 422)  # owner 只经邀请或 create-owner 产生

    users = client.get("/api/system/users?type=internal", headers=owner_headers).json()
    owner_role = next(x["id"] for u in users if u["id"] == owner2.id for x in u["roles"])
    r = client.delete(f"/api/system/users/{owner2.id}/roles/{owner_role}", headers=owner_headers)
    assert r.status_code == 409 and r.json()["code"] == "OWNER_ROLE"

    # 客户账号解除绑定后看不到任何客户；换客户要重新邀请
    headers = login(customer)
    binding = next(u for u in client.get("/api/system/users?type=client", headers=owner_headers).json()
                   if u["id"] == customer.id)["roles"][0]["id"]  # fmt: skip
    assert client.delete(f"/api/system/users/{customer.id}/roles/{binding}", headers=owner_headers).status_code == 200
    assert client.get("/api/auth/me", headers=headers).json()["workspaces"] == []
    other = make_workspace()
    assert _invite(client, owner_headers, customer.email, "client", other).status_code == 201
