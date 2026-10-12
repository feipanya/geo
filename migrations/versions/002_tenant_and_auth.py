"""002 tenant_and_auth：① 租户与账号 + audit_log 分区父表"""

from migrations.helpers import run_sql

revision = "002"
down_revision = "001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql("002_up.sql")


def downgrade() -> None:
    run_sql("002_down.sql")
