"""001 extensions_and_role：扩展、geo_app 角色与默认权限（《数据库设计》§1）"""

from migrations.helpers import run_sql, set_app_password

revision = "001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    set_app_password()
    run_sql("001_up.sql")


def downgrade() -> None:
    run_sql("001_down.sql")
