"""015 m5_delivery：账号分列约束、告警重推、复盘报告快照、客户交付设置（《数据库设计》§4 ⑫）"""

from migrations.helpers import run_sql

revision = "015"
down_revision = "014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql("015_up.sql")


def downgrade() -> None:
    run_sql("015_down.sql")
