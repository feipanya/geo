"""011 seed_dict：平台字典与默认告警规则"""

from migrations.helpers import run_sql

revision = "011"
down_revision = "010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql("011_up.sql")


def downgrade() -> None:
    run_sql("011_down.sql")
