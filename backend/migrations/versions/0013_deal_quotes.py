"""Quotes (self-serve F): the Stripe quote id of an applied deal."""

from alembic import op
import sqlalchemy as sa

revision = "0013_deal_quotes"
down_revision = "0012_usage_alerts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("deal_requests") as batch:
        batch.add_column(sa.Column("stripe_quote_id", sa.String(100)))


def downgrade() -> None:
    with op.batch_alter_table("deal_requests") as batch:
        batch.drop_column("stripe_quote_id")
