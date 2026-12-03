from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012_security_event_dedupe"
down_revision: str | None = "0011_webhook_evaluation_dispatch"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "security_events",
        sa.Column("dedupe_key", sa.String(length=255), nullable=True),
    )
    op.create_index(
        "uq_security_events_dedupe_key",
        "security_events",
        ["dedupe_key"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("uq_security_events_dedupe_key", table_name="security_events")
    op.drop_column("security_events", "dedupe_key")
