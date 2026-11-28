from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op
import app.models.types  # noqa: F401


revision: str = "0003_mcp_config"
down_revision: Union[str, None] = "0002_fk_rules"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "mcp_configs",
        sa.Column("id", app.models.types.UUIDString(length=36), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("endpoint_url", sa.String(length=2048), nullable=False),
        sa.Column("model_provider", sa.String(length=50), nullable=False),
        sa.Column("guardrail_enabled", sa.Boolean(), nullable=False),
        sa.Column("rate_limit", sa.Integer(), nullable=False),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_mcp_configs_name"), "mcp_configs", ["name"], unique=True)


def downgrade() -> None:
    op.drop_index(op.f("ix_mcp_configs_name"), table_name="mcp_configs")
    op.drop_table("mcp_configs")
