"""密码、令牌、MFA 的底层原语。业务流程在 services/auth.py。"""

import hashlib
import hmac
import secrets
from datetime import timedelta
from typing import Any

import jwt
import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings
from app.core.timeutil import utcnow

_hasher = PasswordHasher()  # argon2id
MIN_PASSWORD_LENGTH = 10
RECOVERY_CODE_COUNT = 10
_RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # 去掉易混淆的 0/O、1/I


# ---- 密码 ----------------------------------------------------------------


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    if not password_hash:
        return False
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


# 用户不存在时也做一次同等耗时的校验，避免靠响应时间探测邮箱是否注册
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


def burn_password_check(password: str) -> None:
    verify_password(_DUMMY_HASH, password)


# ---- 一次性令牌（邀请、refresh token）：只存哈希 ---------------------------


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ---- JWT -----------------------------------------------------------------


def encode_jwt(claims: dict[str, Any], ttl: timedelta) -> str:
    now = utcnow()
    payload = {**claims, "iat": now, "exp": now + ttl}
    return jwt.encode(payload, get_settings().jwt_secret.get_secret_value(), algorithm="HS256")


def decode_jwt(token: str, *, purpose: str) -> dict[str, Any] | None:
    try:
        claims = jwt.decode(token, get_settings().jwt_secret.get_secret_value(), algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
    return claims if claims.get("typ") == purpose else None


# ---- MFA -----------------------------------------------------------------


def _fernet() -> Fernet:
    return Fernet(get_settings().mfa_encryption_key.get_secret_value())


def new_mfa_secret() -> str:
    return pyotp.random_base32()


def encrypt_mfa_secret(secret: str) -> str:
    return _fernet().encrypt(secret.encode()).decode()


def decrypt_mfa_secret(enc: str) -> str | None:
    try:
        return _fernet().decrypt(enc.encode()).decode()
    except InvalidToken:
        return None


# 其他要加密存的凭据（客户的群机器人地址与签名密钥，M5）：与 MFA 密钥同一把钥匙、同一套机制
encrypt_secret = encrypt_mfa_secret
decrypt_secret = decrypt_mfa_secret


def mfa_provisioning_uri(secret: str, email: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name="GEO 系统")


def verify_totp(secret: str, code: str) -> bool:
    return pyotp.TOTP(secret).verify(code.strip(), valid_window=1)


def new_recovery_codes() -> list[str]:
    codes = []
    for _ in range(RECOVERY_CODE_COUNT):
        raw = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(10))
        codes.append(f"{raw[:5]}-{raw[5:]}")
    return codes


def normalize_recovery_code(code: str) -> str:
    return code.strip().upper().replace("-", "").replace(" ", "")


def recovery_code_hash(code: str) -> str:
    return token_hash(normalize_recovery_code(code))


def constant_time_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a, b)
