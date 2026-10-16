"""014 m4_review：审核记录表与它的行级安全（《数据库设计》§4 ⑪）"""

from migrations.helpers import run_sql

revision = "014"
down_revision = "013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql("014_up.sql")


def downgrade() -> None:
    run_sql("014_down.sql")
