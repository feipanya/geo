"""004 question_and_keyword：③ 问题与词库"""

from migrations.helpers import run_sql

revision = "004"
down_revision = "003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql("004_up.sql")


def downgrade() -> None:
    run_sql("004_down.sql")
