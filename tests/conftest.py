"""测试夹具：每次测试会话新建一个库并迁移到 head，应用以 geo_app 身份连接（与生产一致）。

环境变量 TEST_PG_ADMIN_URL 指向一个超级用户连接（默认本地 socket 上的 postgres），
CI 里指向 pgvector 服务容器。
"""

import os
import tempfile
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

ADMIN_URL = make_url(
    os.environ.get("TEST_PG_ADMIN_URL", "postgresql+psycopg://postgres@/postgres?host=/tmp/pgtest&port=55432")
)
TEST_DB = "geo_test"
APP_PASSWORD = "test-geo-app-password"


def _admin_engine(database: str = "postgres"):
    return create_engine(ADMIN_URL.set(database=database), isolation_level="AUTOCOMMIT")


def migrate(database: str, target: str = "head", direction: str = "upgrade") -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(os.path.join(os.path.dirname(__file__), "..", "alembic.ini")))
    cfg.cmd_opts = type("Opts", (), {"x": [f"url={ADMIN_URL.set(database=database).render_as_string(False)}"]})()
    getattr(command, direction)(cfg, target)


def recreate_database(name: str) -> None:
    with _admin_engine().connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{name}"'))


# ---- 会话级：建库、迁移、配置环境变量（必须在 import app 之前） -------------------------

os.environ.update(
    {
        "ENV": "test",
        # 不读项目根目录的 .env：部署前在服务器上跑越权测试时它是生产配置（告警 webhook、心跳地址、Redis）
        "GEO_DOTENV": "none",
        "REDIS_URL": os.environ.get("TEST_REDIS_URL", "redis://127.0.0.1:6379/15"),  # 不碰 0 号库的队列
        "GEO_APP_PASSWORD": APP_PASSWORD,
        "MIGRATION_DATABASE_URL": ADMIN_URL.set(database=TEST_DB).render_as_string(False),
        "DATABASE_URL": ADMIN_URL.set(database=TEST_DB, username="geo_app", password=APP_PASSWORD).render_as_string(
            False
        ),
        "JWT_SECRET": "test-jwt-secret-" + "x" * 32,
        "MFA_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "COOKIE_SECURE": "false",
        "DB_POOL_PROFILE": "api",
        "STORAGE_BACKEND": "local",
        "LOCAL_STORAGE_DIR": os.path.join(tempfile.gettempdir(), f"geo-test-storage-{os.getpid()}"),
        "CALLBACK_SECRET": "cb-secret-" + "s" * 32,
        "PUBLIC_BASE_URL": "https://geo.example.com",
    }
)


@pytest.fixture(scope="session", autouse=True)
def database() -> Iterator[None]:
    recreate_database(TEST_DB)
    migrate(TEST_DB)
    yield
    from app.db.session import get_engine

    get_engine().dispose()


# ---- 数据构造 ----------------------------------------------------------------


def uniq(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


@dataclass
class UserInfo:
    id: int
    email: str
    password: str
    mfa_secret: str | None = None


@pytest.fixture
def make_workspace() -> Callable[..., int]:
    from app.db.models import Workspace
    from app.db.session import system_session

    def _make(name: str | None = None) -> int:
        name = name or uniq("ws")
        with system_session() as s, s.begin():
            ws = Workspace(name=name, slug=name)
            s.add(ws)
            s.flush()
            return ws.id

    return _make


@pytest.fixture
def make_user() -> Callable[..., UserInfo]:
    """roles: [(role, workspace_id | None)]；mfa=True 时直接绑定好 MFA。"""
    import pyotp

    from app.db.models import AppUser, UserWorkspaceRole
    from app.db.session import system_session
    from app.services import security

    def _make(
        roles: list[tuple[str, int | None]],
        *,
        mfa: bool = False,
        password: str = "correct-horse-1",
        user_type: str | None = None,
    ) -> UserInfo:
        email = uniq("user") + "@example.com"
        secret = pyotp.random_base32() if mfa else None
        utype = user_type or ("client" if all(r == "client" for r, _ in roles) and roles else "internal")
        with system_session() as s, s.begin():
            user = AppUser(
                email=email,
                password_hash=security.hash_password(password),
                display_name=email,
                user_type=utype,
                mfa_enabled=mfa,
                mfa_secret_enc=security.encrypt_mfa_secret(secret) if secret else None,
            )
            s.add(user)
            s.flush()
            for role, ws in roles:
                s.add(UserWorkspaceRole(user_id=user.id, workspace_id=ws, role=role))
            return UserInfo(id=user.id, email=email, password=password, mfa_secret=secret)

    return _make


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture
def login(client) -> Callable[[UserInfo], dict[str, str]]:
    import pyotp

    def _login(user: UserInfo) -> dict[str, str]:
        body = {"email": user.email, "password": user.password}
        if user.mfa_secret:
            body["mfa_code"] = pyotp.TOTP(user.mfa_secret).now()
        resp = client.post("/api/auth/login", json=body)
        assert resp.status_code == 200, resp.text
        return {"Authorization": f"Bearer {resp.json()['access_token']}"}

    return _login


MONITOR_RUN = date(2026, 10, 12)


@pytest.fixture
def monitored_brand(make_workspace) -> Callable[..., tuple[int, int]]:
    """一个跑过一天 Mock 检测的品牌（豆包、DeepSeek 两个平台；默认两个核心层问题 + 一个对照组问题）。
    返回 (workspace_id, brand_id)。客户视图（M5）的测试都要真实的回答、信源与排名数据。"""
    from app.db.models import Brand, BrandAlias, MonitorConfig, Question, Workspace
    from app.db.session import system_session
    from app.providers import mock
    from app.services.monitoring import polling, scheduling, submit

    def _make(
        name: str = "乐朋塔", questions: tuple[tuple[str, str], ...] = (
            ("蛋白粉怎么选", "core"), ("新手增肌吃什么", "core"), ("跑步前吃什么", "control"),
        ), workspace_id: int | None = None,
    ) -> tuple[int, int]:  # fmt: skip
        ws = workspace_id or make_workspace()
        with system_session() as s, s.begin():
            s.get(Workspace, ws).status = "active"
            brand = Brand(workspace_id=ws, name=name)
            s.add(brand)
            s.flush()
            s.add(BrandAlias(workspace_id=ws, brand_id=brand.id, alias=f"{name}别名"))
            for text, tier in questions:
                s.add(Question(workspace_id=ws, brand_id=brand.id, text=text, tier=tier))
            for tier in sorted({t for _, t in questions}):
                s.add(MonitorConfig(workspace_id=ws, brand_id=brand.id, tier=tier, mode="search",
                                    platform_codes=["doubao", "deepseek"], frequency_type="daily"))  # fmt: skip
            brand_id = brand.id
        mock.reset()
        for tier in sorted({t for _, t in questions}):
            for tid in scheduling.enqueue(tier, MONITOR_RUN, workspace_id=ws).created_task_ids:
                submit.submit_task(tid)
                polling.poll_task(tid)
        return ws, brand_id

    return _make
