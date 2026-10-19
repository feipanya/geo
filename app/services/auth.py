"""认证流程（A-04 – A-07）。账号相关表在 RLS 之外按用户读取，统一用 system_session()。

- 登录失败 5 次锁定 15 分钟；MFA 码错误同样计入失败次数
- owner 强制 MFA：密码正确但未绑定时，只发 10 分钟有效的 setup_token，不发登录令牌
- refresh token 只存哈希，每次刷新轮换；每个请求都校验会话未吊销，强制下线立即生效
- 邀请制：不允许管理员代设密码；已有密码的账号接受新邀请时必须输入原密码
- 账号类型不互转（M5）：内部账号不能收客户邀请、反过来也不行；一个客户账号只绑一个客户。邀请与接受时各校验一次
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.errors import Conflict, Forbidden, NotFound, TooManyRequests, Unauthorized, Unprocessable
from app.core.timeutil import utcnow
from app.db.models import AppUser, Invitation, MfaRecoveryCode, UserSession, UserWorkspaceRole, Workspace
from app.db.session import system_session
from app.services import security
from app.services.audit import CLI_ACTOR, Action, Actor, record
from app.services.permissions import Role

LOCKOUT_THRESHOLD = 5
LOCKOUT_DURATION = timedelta(minutes=15)
MFA_SETUP_TTL = timedelta(minutes=10)
INVITATION_TTL = timedelta(hours=72)


@dataclass(frozen=True)
class Tokens:
    access_token: str
    refresh_token: str
    expires_in: int  # 秒
    user_type: str  # internal / client：前端据此决定登录后去管理端还是客户视图，免得客户账号先撞一次 403


@dataclass(frozen=True)
class CurrentUser:
    id: int
    email: str
    display_name: str
    user_type: str
    session_id: int
    is_owner: bool
    # workspace_id → 该 workspace 下的角色；owner 的全局角色不在这里
    workspace_roles: dict[int, frozenset[str]] = field(default_factory=dict)

    def actor(self, ip: str | None = None, user_agent: str | None = None) -> Actor:
        return Actor(user_id=self.id, email=self.email, ip=ip, user_agent=user_agent)

    def roles_in(self, workspace_id: int) -> frozenset[str]:
        """在某个客户下的角色；owner 对所有客户都是 owner。没有角色 = 无权访问（对外表现为 404）。"""
        if self.is_owner:
            return frozenset({Role.OWNER.value})
        return self.workspace_roles.get(workspace_id, frozenset())


# ---- 内部工具 --------------------------------------------------------------


def _find_user(s: Session, email: str) -> AppUser | None:
    return s.scalar(
        select(AppUser).where(func.lower(AppUser.email) == email.strip().lower(), AppUser.deleted_at.is_(None))
    )


def _is_owner(s: Session, user_id: int) -> bool:
    return (
        s.scalar(
            select(func.count())
            .select_from(UserWorkspaceRole)
            .where(
                UserWorkspaceRole.user_id == user_id,
                UserWorkspaceRole.role == Role.OWNER,
                UserWorkspaceRole.workspace_id.is_(None),
            )
        )
        > 0
    )


def _register_failure(s: Session, user: AppUser, now: datetime) -> bool:
    """记一次失败；达到阈值则锁定并清零计数。返回是否刚被锁定。"""
    user.failed_attempts += 1
    if user.failed_attempts >= LOCKOUT_THRESHOLD:
        user.locked_until = now + LOCKOUT_DURATION
        user.failed_attempts = 0
        return True
    return False


def _issue_tokens(s: Session, user: AppUser, now: datetime, ip: str | None, ua: str | None) -> Tokens:
    settings = get_settings()
    refresh = security.new_token()
    sess = UserSession(
        user_id=user.id,
        refresh_token_hash=security.token_hash(refresh),
        ip=ip,
        user_agent=ua,
        expires_at=now + timedelta(days=settings.refresh_token_ttl_days),
    )
    s.add(sess)
    s.flush()
    user.failed_attempts = 0
    user.locked_until = None
    user.last_login_at = now
    ttl = timedelta(minutes=settings.access_token_ttl_minutes)
    access = security.encode_jwt({"sub": str(user.id), "sid": sess.id, "typ": "access"}, ttl)
    return Tokens(
        access_token=access, refresh_token=refresh, expires_in=int(ttl.total_seconds()), user_type=user.user_type
    )


def _replace_recovery_codes(s: Session, user_id: int) -> list[str]:
    s.execute(delete(MfaRecoveryCode).where(MfaRecoveryCode.user_id == user_id))
    codes = security.new_recovery_codes()
    s.add_all(MfaRecoveryCode(user_id=user_id, code_hash=security.recovery_code_hash(c)) for c in codes)
    return codes


def _check_password_policy(password: str) -> None:
    if len(password) < security.MIN_PASSWORD_LENGTH:
        raise Unprocessable(f"密码至少 {security.MIN_PASSWORD_LENGTH} 位", code="WEAK_PASSWORD")


# ---- 登录 / 刷新 / 登出 ------------------------------------------------------


def login(
    email: str,
    password: str,
    *,
    mfa_code: str | None = None,
    recovery_code: str | None = None,
    ip: str | None = None,
    user_agent: str | None = None,
) -> Tokens:
    now = utcnow()
    outcome: Exception | None = None
    audits: list[tuple[Action, Actor, dict]] = []
    tokens: Tokens | None = None

    with system_session() as s, s.begin():
        user = _find_user(s, email)
        anon = Actor(user_id=None, email=email, ip=ip, user_agent=user_agent)
        if user is None or not user.is_active:
            security.burn_password_check(password)
            audits.append((Action.LOGIN_FAILED, anon, {"reason": "unknown_or_inactive"}))
            outcome = Unauthorized("邮箱或密码错误", code="INVALID_CREDENTIALS")
        else:
            actor = Actor(user_id=user.id, email=user.email, ip=ip, user_agent=user_agent)
            if user.locked_until and user.locked_until > now:
                audits.append((Action.LOGIN_FAILED, actor, {"reason": "locked"}))
                outcome = TooManyRequests(
                    "失败次数过多，账号已临时锁定",
                    code="ACCOUNT_LOCKED",
                    detail={"locked_until": user.locked_until.isoformat()},
                )
            elif not security.verify_password(user.password_hash, password):
                locked = _register_failure(s, user, now)
                audits.append((Action.ACCOUNT_LOCKED if locked else Action.LOGIN_FAILED, actor, {"reason": "password"}))
                outcome = Unauthorized("邮箱或密码错误", code="INVALID_CREDENTIALS")
            elif user.mfa_enabled:
                outcome, factor_audit = _check_second_factor(s, user, actor, now, mfa_code, recovery_code)
                if factor_audit:
                    audits.append(factor_audit)
            elif _is_owner(s, user.id):
                setup = security.encode_jwt({"sub": str(user.id), "typ": "mfa_setup"}, MFA_SETUP_TTL)
                outcome = Forbidden("owner 必须先绑定 MFA", code="MFA_SETUP_REQUIRED", detail={"setup_token": setup})
            if outcome is None:
                tokens = _issue_tokens(s, user, now, ip, user_agent)
                audits.append((Action.LOGIN, actor, {}))

    for action, who, detail in audits:  # 独立事务：失败事件不能随主事务一起回滚
        record(action, who, detail=detail or None)
    if outcome is not None:
        raise outcome
    assert tokens is not None
    return tokens


def _check_second_factor(
    s: Session, user: AppUser, actor: Actor, now: datetime, mfa_code: str | None, recovery_code: str | None
) -> tuple[Exception | None, tuple | None]:
    if not mfa_code and not recovery_code:
        return Unauthorized("请输入 MFA 验证码或恢复码", code="MFA_REQUIRED"), None
    if mfa_code:
        secret = security.decrypt_mfa_secret(user.mfa_secret_enc or "")
        if secret and security.verify_totp(secret, mfa_code):
            return None, None
    else:
        code = s.scalar(
            select(MfaRecoveryCode).where(
                MfaRecoveryCode.user_id == user.id,
                MfaRecoveryCode.used_at.is_(None),
                MfaRecoveryCode.code_hash == security.recovery_code_hash(recovery_code or ""),
            )
        )
        if code is not None:
            code.used_at = now
            return None, (Action.RECOVERY_CODE_USED, actor, {"recovery_code_id": code.id})
    locked = _register_failure(s, user, now)
    return (
        Unauthorized("验证码错误", code="MFA_INVALID"),
        (Action.ACCOUNT_LOCKED if locked else Action.LOGIN_FAILED, actor, {"reason": "mfa"}),
    )


def refresh(refresh_token: str) -> Tokens:
    now = utcnow()
    settings = get_settings()
    with system_session() as s, s.begin():
        sess = s.scalar(
            select(UserSession)
            .where(
                UserSession.refresh_token_hash == security.token_hash(refresh_token),
                UserSession.revoked_at.is_(None),
                UserSession.expires_at > now,
            )
            .with_for_update()
        )
        user = s.get(AppUser, sess.user_id) if sess else None
        if sess is None or user is None or not user.is_active or user.deleted_at:
            raise Unauthorized("登录已过期，请重新登录", code="REFRESH_INVALID")
        new_refresh = security.new_token()  # 轮换：旧 refresh token 立即失效
        sess.refresh_token_hash = security.token_hash(new_refresh)
        ttl = timedelta(minutes=settings.access_token_ttl_minutes)
        access = security.encode_jwt({"sub": str(user.id), "sid": sess.id, "typ": "access"}, ttl)
    return Tokens(
        access_token=access, refresh_token=new_refresh, expires_in=int(ttl.total_seconds()), user_type=user.user_type
    )


def logout(user: CurrentUser, actor: Actor) -> None:
    with system_session() as s, s.begin():
        s.execute(
            update(UserSession)
            .where(UserSession.id == user.session_id, UserSession.revoked_at.is_(None))
            .values(revoked_at=utcnow())
        )
    record(Action.LOGOUT, actor)


def revoke_all_sessions(user_id: int, actor: Actor) -> int:
    with system_session() as s, s.begin():
        n = s.execute(
            update(UserSession)
            .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
            .values(revoked_at=utcnow())
        ).rowcount
    record(Action.SESSIONS_REVOKED, actor, object_type="app_user", object_id=user_id, detail={"count": n})
    return n


def resolve_access_token(token: str) -> CurrentUser:
    """每个请求都查会话：吊销后下一个请求立即 401（A-04）。"""
    claims = security.decode_jwt(token, purpose="access")
    if claims is None:
        raise Unauthorized()
    now = utcnow()
    with system_session() as s, s.begin():
        sess = s.get(UserSession, claims.get("sid"))
        if sess is None or sess.revoked_at or sess.expires_at <= now or str(sess.user_id) != claims.get("sub"):
            raise Unauthorized()
        user = s.get(AppUser, sess.user_id)
        if user is None or not user.is_active or user.deleted_at:
            raise Unauthorized()
        rows = s.execute(
            select(UserWorkspaceRole.workspace_id, UserWorkspaceRole.role).where(UserWorkspaceRole.user_id == user.id)
        ).all()
    is_owner = any(ws is None and role == Role.OWNER for ws, role in rows)
    by_ws: dict[int, set[str]] = {}
    for ws, role in rows:
        if ws is not None:
            by_ws.setdefault(ws, set()).add(role)
    return CurrentUser(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        user_type=user.user_type,
        session_id=sess.id,
        is_owner=is_owner,
        workspace_roles={k: frozenset(v) for k, v in by_ws.items()},
    )


# ---- MFA -----------------------------------------------------------------


def user_id_from_setup_token(token: str) -> int:
    claims = security.decode_jwt(token, purpose="mfa_setup")
    if claims is None:
        raise Unauthorized("绑定链接已过期，请重新登录", code="SETUP_TOKEN_INVALID")
    return int(claims["sub"])


def mfa_setup(user_id: int) -> tuple[str, str]:
    """生成待确认的 TOTP 密钥（加密落库），返回 (secret, otpauth URI)。验证通过前不生效。"""
    with system_session() as s, s.begin():
        user = s.get(AppUser, user_id)
        if user is None:
            raise Unauthorized()
        if user.mfa_enabled:
            raise Conflict("MFA 已绑定；更换设备请先用恢复码或 CLI 重置", code="MFA_ALREADY_ENABLED")
        secret = security.new_mfa_secret()
        user.mfa_secret_enc = security.encrypt_mfa_secret(secret)
        return secret, security.mfa_provisioning_uri(secret, user.email)


def mfa_verify(
    user_id: int, code: str, *, issue_login: bool, ip: str | None = None, user_agent: str | None = None
) -> tuple[list[str], Tokens | None]:
    """确认绑定，返回只展示一次的恢复码；首次登录绑定（setup_token）时顺带完成登录。"""
    now = utcnow()
    with system_session() as s, s.begin():
        user = s.get(AppUser, user_id)
        if user is None or user.mfa_enabled or not user.mfa_secret_enc:
            raise Conflict("没有待确认的 MFA 绑定", code="MFA_NOT_PENDING")
        secret = security.decrypt_mfa_secret(user.mfa_secret_enc)
        if not secret or not security.verify_totp(secret, code):
            raise Unauthorized("验证码错误", code="MFA_INVALID")
        user.mfa_enabled = True
        codes = _replace_recovery_codes(s, user.id)
        tokens = _issue_tokens(s, user, now, ip, user_agent) if issue_login else None
        actor = Actor(user_id=user.id, email=user.email, ip=ip, user_agent=user_agent)
    record(Action.MFA_ENABLED, actor)
    if tokens:
        record(Action.LOGIN, actor)
    return codes, tokens


def regenerate_recovery_codes(user: CurrentUser, mfa_code: str, actor: Actor) -> list[str]:
    with system_session() as s, s.begin():
        row = s.get(AppUser, user.id)
        secret = security.decrypt_mfa_secret(row.mfa_secret_enc or "") if row and row.mfa_enabled else None
        if not secret or not security.verify_totp(secret, mfa_code):
            raise Unauthorized("验证码错误", code="MFA_INVALID")
        codes = _replace_recovery_codes(s, user.id)
    record(Action.RECOVERY_CODES_REGENERATED, actor)
    return codes


def reset_mfa(email: str) -> None:
    """CLI 专用（需要服务器 SSH）：清除绑定与恢复码、吊销全部会话，下次登录强制重新绑定。"""
    with system_session() as s, s.begin():
        user = _find_user(s, email)
        if user is None:
            raise NotFound(f"用户不存在：{email}")
        user.mfa_enabled = False
        user.mfa_secret_enc = None
        s.execute(delete(MfaRecoveryCode).where(MfaRecoveryCode.user_id == user.id))
        s.execute(
            update(UserSession)
            .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
            .values(revoked_at=utcnow())
        )
        user_id = user.id
    record(Action.MFA_RESET, CLI_ACTOR, object_type="app_user", object_id=user_id, detail={"email": email})


# ---- 密码 / 邀请 -----------------------------------------------------------


def change_password(user: CurrentUser, old: str, new: str, actor: Actor) -> None:
    _check_password_policy(new)
    with system_session() as s, s.begin():
        row = s.get(AppUser, user.id)
        if row is None or not security.verify_password(row.password_hash, old):
            raise Unauthorized("原密码错误", code="INVALID_CREDENTIALS")
        row.password_hash = security.hash_password(new)
        row.updated_at = utcnow()
        s.execute(
            update(UserSession)
            .where(UserSession.user_id == user.id, UserSession.id != user.session_id, UserSession.revoked_at.is_(None))
            .values(revoked_at=utcnow())
        )
    record(Action.PASSWORD_CHANGED, actor)


def _check_account_type(s: Session, email: str, role: str, workspace_id: int | None) -> None:
    """已有账号的类型必须与邀请的角色一致；客户账号已绑定别的客户时不能再绑（迁移 015 的部分唯一索引兜底）。"""
    user = _find_user(s, email)
    if user is None:
        return
    if (role == Role.CLIENT) != (user.user_type == "client"):
        kind = "客户" if user.user_type == "client" else "内部"
        raise Conflict(f"该邮箱已是{kind}账号，账号类型不能互转；请换一个邮箱", code="USER_TYPE_MISMATCH")
    if role == Role.CLIENT:
        bound = s.scalar(
            select(UserWorkspaceRole.workspace_id).where(
                UserWorkspaceRole.user_id == user.id, UserWorkspaceRole.role == Role.CLIENT
            )
        )
        if bound is not None and bound != workspace_id:
            raise Conflict("该客户账号已绑定别的客户；一个客户账号只能看一个客户", code="CLIENT_ALREADY_BOUND")


def create_invitation(email: str, role: Role, workspace_id: int | None, actor: Actor) -> str:
    """返回原始邀请 token（只出现这一次，库里只存哈希）。同一邮箱、角色、客户的旧邀请作废，只有最新一封有效。"""
    if (role is Role.OWNER) != (workspace_id is None):
        raise Unprocessable("owner 是全局角色，不绑定客户；其他角色必须指定客户", code="INVALID_ROLE_SCOPE")
    email = email.strip().lower()
    token = security.new_token()
    with system_session() as s, s.begin():
        if workspace_id is not None:
            ws = s.get(Workspace, workspace_id)
            if ws is None or ws.deleted_at is not None:
                raise NotFound("客户不存在")
        _check_account_type(s, email, role.value, workspace_id)
        s.execute(
            update(Invitation)
            .where(
                func.lower(Invitation.email) == email,
                Invitation.role == role.value,
                Invitation.workspace_id.is_(None) if workspace_id is None else Invitation.workspace_id == workspace_id,
                Invitation.accepted_at.is_(None),
                Invitation.revoked_at.is_(None),
            )
            .values(revoked_at=utcnow())
        )
        inv = Invitation(
            email=email,
            workspace_id=workspace_id,
            role=role.value,
            token_hash=security.token_hash(token),
            invited_by=actor.user_id,
            expires_at=utcnow() + INVITATION_TTL,
        )
        s.add(inv)
        s.flush()
        inv_id = inv.id
    record(
        Action.INVITATION_CREATED,
        actor,
        workspace_id=workspace_id,
        object_type="invitation",
        object_id=inv_id,
        detail={"email": email, "role": role.value},
    )
    return token


def create_owner_invitation(email: str) -> str:
    """CLI create-owner：只在还没有任何 owner 时可用，用来产生第一个账号。"""
    with system_session() as s, s.begin():
        exists = (
            s.scalar(select(func.count()).select_from(UserWorkspaceRole).where(UserWorkspaceRole.role == Role.OWNER))
            > 0
        )
    if exists:
        raise Conflict("已存在 owner；新增账号请走邀请流程", code="OWNER_EXISTS")
    return create_invitation(email, Role.OWNER, None, CLI_ACTOR)


def accept_invitation(
    token: str, password: str, display_name: str | None, *, ip: str | None = None, user_agent: str | None = None
) -> None:
    now = utcnow()
    with system_session() as s, s.begin():
        inv = s.scalar(
            select(Invitation)
            .where(
                Invitation.token_hash == security.token_hash(token),
                Invitation.accepted_at.is_(None),
                Invitation.revoked_at.is_(None),
                Invitation.expires_at > now,
            )
            .with_for_update()
        )
        if inv is None:
            raise Unprocessable("邀请链接无效或已过期", code="INVITATION_INVALID")
        _check_account_type(s, inv.email, inv.role, inv.workspace_id)  # 发出邀请后情况可能变了，接受时再校验一次
        user = _find_user(s, inv.email)
        if user is None:
            _check_password_policy(password)
            user = AppUser(
                email=inv.email,
                password_hash=security.hash_password(password),
                display_name=display_name or inv.email.split("@")[0],
                user_type="client" if inv.role == Role.CLIENT else "internal",
            )
            s.add(user)
            s.flush()
        elif user.password_hash and not security.verify_password(user.password_hash, password):
            # 账号已存在：邀请只能追加角色，不能借邀请改掉别人的密码
            raise Unauthorized("该邮箱已有账号，请输入原密码确认", code="INVALID_CREDENTIALS")
        elif not user.password_hash:
            _check_password_policy(password)
            user.password_hash = security.hash_password(password)
        already = (
            s.scalar(
                select(func.count())
                .select_from(UserWorkspaceRole)
                .where(
                    UserWorkspaceRole.user_id == user.id,
                    UserWorkspaceRole.role == inv.role,
                    UserWorkspaceRole.workspace_id.is_(None)
                    if inv.workspace_id is None
                    else UserWorkspaceRole.workspace_id == inv.workspace_id,
                )
            )
            > 0
        )
        if not already:
            s.add(UserWorkspaceRole(user_id=user.id, workspace_id=inv.workspace_id, role=inv.role))
        inv.accepted_at = now
        actor = Actor(user_id=user.id, email=user.email, ip=ip, user_agent=user_agent)
        detail = {"invitation_id": inv.id, "role": inv.role}
        ws = inv.workspace_id
    record(Action.INVITATION_ACCEPTED, actor, workspace_id=ws, detail=detail)
