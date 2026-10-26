"""017 m7_query_plans：按品牌查回答的索引、应用角色总是按实际参数规划（《数据库设计》§4 ⑭）"""

from migrations.helpers import run_sql

revision = "017"
down_revision = "016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql("017_up.sql")


def downgrade() -> None:
    run_sql("017_down.sql")
