"""Alembic 环境。全部迁移用同一个迁移角色执行（《数据库设计》§1、§8），否则默认权限不生效。

连接串优先级：`alembic -x url=...` > 环境变量 / .env 中的 MIGRATION_DATABASE_URL。
"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from migrations.helpers import MigrationSettings

config = context.config
if config.config_file_name:
    fileConfig(config.config_file_name)


def _url() -> str:
    url = context.get_x_argument(as_dictionary=True).get("url")
    if url:
        return url
    settings = MigrationSettings()
    if settings.migration_database_url is None:
        raise SystemExit("缺少 MIGRATION_DATABASE_URL（迁移角色的连接串）")
    return settings.migration_database_url.get_secret_value()


def run_migrations_offline() -> None:
    context.configure(url=_url(), literal_binds=True, transaction_per_migration=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, transaction_per_migration=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
