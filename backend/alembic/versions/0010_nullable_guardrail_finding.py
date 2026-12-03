from collections.abc import Sequence

from alembic import op

import app.models.types

revision: str = "0010_nullable_guardrail_finding"
down_revision: str | None = "0009_webhook_and_security_events"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("guardrail_findings") as batch_op:
        batch_op.alter_column(
            "guardrail_id",
            existing_type=app.models.types.UUIDString(length=36),
            nullable=True,
        )


def downgrade() -> None:
    op.execute("DELETE FROM guardrail_findings WHERE guardrail_id IS NULL")
    with op.batch_alter_table("guardrail_findings") as batch_op:
        batch_op.alter_column(
            "guardrail_id",
            existing_type=app.models.types.UUIDString(length=36),
            nullable=False,
        )
