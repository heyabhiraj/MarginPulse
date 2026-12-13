"""Rate cards (token prices per model) and provider cost-report connections."""

from alembic import op
import sqlalchemy as sa

revision = "0015_rate_cards_providers"
down_revision = "0014_weighted_billing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "rate_cards",
        sa.Column("tenant_id", sa.String(100), primary_key=True),
        sa.Column("provider", sa.String(30), primary_key=True),
        sa.Column("model", sa.String(80), primary_key=True),
        sa.Column("input_micros_per_million", sa.BigInteger(), nullable=False),
        sa.Column("output_micros_per_million", sa.BigInteger(), nullable=False),
        sa.Column("cached_input_micros_per_million", sa.BigInteger()),
        sa.Column("updated_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "provider_connections",
        sa.Column("tenant_id", sa.String(100), primary_key=True),
        sa.Column("provider", sa.String(30), primary_key=True),
        sa.Column("encrypted_key", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True)),
    )


def downgrade() -> None:
    op.drop_table("provider_connections")
    op.drop_table("rate_cards")
