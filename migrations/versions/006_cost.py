"""006 cost：⑤ 成本"""

from migrations.helpers import run_sql

revision = "006"
down_revision = "005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql("006_up.sql")


def downgrade() -> None:
    run_sql("006_down.sql")
