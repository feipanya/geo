"""008 content：⑦ 内容"""

from migrations.helpers import run_sql

revision = "008"
down_revision = "007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql("008_up.sql")


def downgrade() -> None:
    run_sql("008_down.sql")
