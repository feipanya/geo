"""013 m4_content_loop：M4 内容闭环的补列、备份记录表与默认路由（《数据库设计》§4 ⑩）"""

from migrations.helpers import run_sql

revision = "013"
down_revision = "012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql("013_up.sql")


def downgrade() -> None:
    run_sql("013_down.sql")
