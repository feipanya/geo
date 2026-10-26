"""010 partitions_and_rls：分区函数 + 初始分区 + RLS + 权限自检"""

from migrations.helpers import run_sql

revision = "010"
down_revision = "009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql("010_up.sql")


def downgrade() -> None:
    run_sql("010_down.sql")
