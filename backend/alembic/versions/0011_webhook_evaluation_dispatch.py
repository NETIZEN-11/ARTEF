from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

import app.models.types

revision: str = "0011_webhook_evaluation_dispatch"
down_revision: str | None = "0010_nullable_guardrail_finding"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("github_webhook_deliveries") as batch_op:
        batch_op.add_column(
            sa.Column(
                "dispatch_status",
                sa.String(length=24),
                server_default="received",
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "evaluation_run_id",
                app.models.types.UUIDString(length=36),
                nullable=True,
            )
        )
        batch_op.create_foreign_key(
            "fk_github_webhook_deliveries_evaluation_run_id_runs",
            "runs",
            ["evaluation_run_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index(
            "ix_github_webhook_deliveries_evaluation_run_id",
            ["evaluation_run_id"],
        )


def downgrade() -> None:
    with op.batch_alter_table("github_webhook_deliveries") as batch_op:
        batch_op.drop_index("ix_github_webhook_deliveries_evaluation_run_id")
        batch_op.drop_constraint(
            "fk_github_webhook_deliveries_evaluation_run_id_runs",
            type_="foreignkey",
        )
        batch_op.drop_column("evaluation_run_id")
        batch_op.drop_column("dispatch_status")
