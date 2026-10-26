"""007 analysis：⑥ 分析（含 answer_effective 视图）"""

from migrations.helpers import run_sql

revision = "007"
down_revision = "006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql("007_up.sql")


def downgrade() -> None:
    run_sql("007_down.sql")
