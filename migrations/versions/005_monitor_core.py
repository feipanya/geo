"""005 monitor_core：④ 监测（raw_answer 等分区父表在此一次建对）"""

from migrations.helpers import run_sql

revision = "005"
down_revision = "004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql("005_up.sql")


def downgrade() -> None:
    run_sql("005_down.sql")
