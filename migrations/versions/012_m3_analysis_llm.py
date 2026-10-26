"""012 m3_analysis_llm：M3 运营价值层的补列、约束与默认路由（《数据库设计》§4 ⑨）"""

from migrations.helpers import run_sql

revision = "012"
down_revision = "011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql("012_up.sql")


def downgrade() -> None:
    run_sql("012_down.sql")
