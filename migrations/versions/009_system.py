"""009 system：⑧ 系统（含 async_job）"""

from migrations.helpers import run_sql

revision = "009"
down_revision = "008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql("009_up.sql")


def downgrade() -> None:
    run_sql("009_down.sql")
