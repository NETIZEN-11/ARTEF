from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_baseline_signatures"
down_revision: str | None = "0007_generic_oidc"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("baselines", sa.Column("signature", sa.Text(), nullable=True))
    op.add_column(
        "baselines",
        sa.Column("signature_algorithm", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "baselines",
        sa.Column("signature_key_id", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("baselines", "signature_key_id")
    op.drop_column("baselines", "signature_algorithm")
    op.drop_column("baselines", "signature")
