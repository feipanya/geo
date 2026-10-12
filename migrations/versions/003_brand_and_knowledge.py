"""003 brand_and_knowledge：② 品牌与知识"""

from migrations.helpers import run_sql

revision = "003"
down_revision = "002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql("003_up.sql")


def downgrade() -> None:
    run_sql("003_down.sql")
