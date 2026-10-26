"""016 m6_data_lifecycle：终止与数据删除时间、导出记录、删除任务、保留期提醒、分区归档登记（《数据库设计》§4 ⑬）"""

from migrations.helpers import run_sql

revision = "016"
down_revision = "015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql("016_up.sql")


def downgrade() -> None:
    run_sql("016_down.sql")
