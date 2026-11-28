from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_optional_run_target_agent"
down_revision: str | None = "0004_model_provider_options"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("runs") as batch_op:
        batch_op.alter_column(
            "target_agent_id",
            existing_type=sa.String(length=36),
            nullable=True,
        )


def downgrade() -> None:
    with op.batch_alter_table("runs") as batch_op:
        batch_op.alter_column(
            "target_agent_id",
            existing_type=sa.String(length=36),
            nullable=False,
        )
