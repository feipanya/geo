"""迁移辅助：每个迁移执行 migrations/sql/ 下对应的 SQL 文件。

用底层驱动原样执行整个文件，而不是 SQLAlchemy text()：文件里有 format('%I')、`::BIGINT`、
多条语句和 DO 块，text() 会把 `:name` 当成绑定参数，带参数执行又会解析 `%`。
"""

from pathlib import Path

from alembic import context, op
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import text

from app.config import PROJECT_ROOT

SQL_DIR = Path(__file__).parent / "sql"


class MigrationSettings(BaseSettings):
    """迁移只需要这两项，不要求 JWT 等应用密钥，方便在 CI 里单独跑迁移。

    放在这里而不是 env.py：env.py 被 import 时会再跑一遍整个迁移流程（Alembic 用别的
    模块名加载它），曾因此开出第二条连接、在 alembic_version 上死锁。
    """

    model_config = SettingsConfigDict(env_file=PROJECT_ROOT / ".env", extra="ignore")
    migration_database_url: SecretStr | None = None
    geo_app_password: SecretStr | None = None


def run_sql(name: str) -> None:
    sql = (SQL_DIR / name).read_text(encoding="utf-8")
    if context.is_offline_mode():  # `alembic upgrade head --sql` 预览：只输出 SQL 文本
        op.execute(text(sql.replace(":", r"\:")))
        return
    with op.get_bind().connection.dbapi_connection.cursor() as cur:
        cur.execute(sql)


def set_app_password() -> None:
    """把 GEO_APP_PASSWORD 以参数化方式交给 001，避免把密码拼进 SQL。"""
    if context.is_offline_mode():
        op.execute(text(r"SELECT set_config('geo.app_password', '<填入 GEO_APP_PASSWORD>', true)"))
        return
    password = MigrationSettings().geo_app_password
    op.get_bind().execute(
        text("SELECT set_config('geo.app_password', :pw, true)"),
        {"pw": password.get_secret_value() if password else ""},
    )
