import pytest
from cryptography.fernet import Fernet

from app.config import ConfigError, Settings, load_settings
from app.services import security
from app.services.permissions import MATRIX, Perm, Role, allowed

BASE = {
    "DATABASE_URL": "postgresql+psycopg://geo_app:x@localhost/geo",
    "MIGRATION_DATABASE_URL": "postgresql+psycopg://postgres:x@localhost/geo",
    "JWT_SECRET": "j" * 40,
    "MFA_ENCRYPTION_KEY": Fernet.generate_key().decode(),
}


@pytest.fixture
def clean_env(monkeypatch):
    for key in [*BASE, "ENV", "GEO_PROVIDER"]:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setitem(Settings.model_config, "env_file", None)  # 不读本机 .env
    return monkeypatch


def test_missing_required_keys_are_listed(clean_env):
    clean_env.setenv("DATABASE_URL", BASE["DATABASE_URL"])
    with pytest.raises(ConfigError) as exc:
        load_settings()
    msg = str(exc.value)
    for key in ("MIGRATION_DATABASE_URL", "JWT_SECRET", "MFA_ENCRYPTION_KEY"):
        assert key in msg


def test_invalid_fernet_key_rejected(clean_env):
    for k, v in {**BASE, "MFA_ENCRYPTION_KEY": "not-a-key"}.items():
        clean_env.setenv(k, v)
    with pytest.raises(ConfigError, match="MFA_ENCRYPTION_KEY"):
        load_settings()


def test_provider_defaults_to_mock_but_production_must_be_explicit(clean_env):
    for k, v in BASE.items():
        clean_env.setenv(k, v)
    assert load_settings().effective_provider == "mock"
    clean_env.setenv("ENV", "production")
    with pytest.raises(ConfigError, match="GEO_PROVIDER"):
        load_settings()


def test_permission_matrix_matches_design():
    # 《管理端功能设计》§7.2
    assert MATRIX[Role.OWNER] == frozenset(Perm)
    assert Perm.VIEW_COST not in MATRIX[Role.OPERATOR]  # operator 看不到成本是刻意的
    assert Perm.REVIEW_ARTICLE not in MATRIX[Role.OPERATOR]
    assert Perm.GENERATE_ARTICLE not in MATRIX[Role.REVIEWER]
    assert MATRIX[Role.CLIENT] == {Perm.VIEW_MONITOR, Perm.EXPORT_DATA}
    assert allowed({"reviewer", "operator"}, Perm.REVIEW_ARTICLE)
    assert not allowed({"unknown-role"}, Perm.VIEW_MONITOR)


def test_recovery_codes_are_unique_and_normalized():
    codes = security.new_recovery_codes()
    assert len(codes) == len(set(codes)) == 10
    assert all(len(c) == 11 and c[5] == "-" for c in codes)
    assert security.recovery_code_hash(codes[0].lower().replace("-", " ")) == security.recovery_code_hash(codes[0])


def test_mfa_secret_encryption_roundtrip(clean_env):
    for k, v in BASE.items():
        clean_env.setenv(k, v)
    from app.config import get_settings

    get_settings.cache_clear()
    try:
        enc = security.encrypt_mfa_secret("JBSWY3DPEHPK3PXP")
        assert "JBSWY3DPEHPK3PXP" not in enc
        assert security.decrypt_mfa_secret(enc) == "JBSWY3DPEHPK3PXP"
        assert security.decrypt_mfa_secret("garbage") is None
    finally:
        get_settings.cache_clear()


def test_env_example_parses_when_copied_as_is(clean_env, tmp_path):
    """照 .env.example 复制、只填必需项就能启动：留空的可选项按未配置处理，而不是空字符串。"""
    from app.config import PROJECT_ROOT

    text = (PROJECT_ROOT / ".env.example").read_text()
    text = text.replace("JWT_SECRET=\n", f"JWT_SECRET={BASE['JWT_SECRET']}\n")
    text = text.replace("MFA_ENCRYPTION_KEY=\n", f"MFA_ENCRYPTION_KEY={BASE['MFA_ENCRYPTION_KEY']}\n")
    env_file = tmp_path / ".env"
    env_file.write_text(text)
    for key in ("PUBLIC_BASE_URL", "CALLBACK_SECRET", "STORAGE_BACKEND", "PROVIDER_QPS"):
        clean_env.delenv(key, raising=False)
    s = Settings(_env_file=env_file)
    assert s.geo_provider is None and s.effective_provider == "mock"
    assert s.callback_secret is None and s.public_base_url is None and s.storage_backend == "local"
