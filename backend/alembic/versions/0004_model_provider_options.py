from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_model_provider_options"
down_revision: str | None = "0003_mcp_config"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_PROVIDERS = (
    "'OPENAI', 'OPENAI_COMPATIBLE', 'ANTHROPIC', 'GOOGLE', 'COHERE', "
    "'MISTRAL', 'OLLAMA', 'LOCAL', 'MOCK'"
)


def upgrade() -> None:
    with op.batch_alter_table("model_configs") as batch_op:
        batch_op.drop_constraint("modelprovider", type_="check")
        batch_op.alter_column(
            "provider",
            existing_type=sa.String(length=9),
            type_=sa.String(length=17),
            existing_nullable=False,
        )
        batch_op.create_check_constraint(
            "modelprovider",
            f"provider IN ({_PROVIDERS})",
        )


def downgrade() -> None:
    with op.batch_alter_table("model_configs") as batch_op:
        batch_op.drop_constraint("modelprovider", type_="check")
        batch_op.alter_column(
            "provider",
            existing_type=sa.String(length=17),
            type_=sa.String(length=9),
            existing_nullable=False,
        )
        batch_op.create_check_constraint(
            "modelprovider",
            "provider IN ('OPENAI', 'ANTHROPIC', 'GOOGLE', 'COHERE', "
            "'MISTRAL', 'LOCAL', 'MOCK')",
        )
