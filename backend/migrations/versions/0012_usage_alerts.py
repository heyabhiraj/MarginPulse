"""Usage alerts (self-serve D): the Stripe billing alert id and threshold set on an end customer."""

from alembic import op
import sqlalchemy as sa

revision = "0012_usage_alerts"
down_revision = "0011_invoice_footer"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("end_customers") as batch:
        batch.add_column(sa.Column("stripe_alert_id", sa.String(100)))
        batch.add_column(sa.Column("alert_threshold_units", sa.BigInteger()))


def downgrade() -> None:
    with op.batch_alter_table("end_customers") as batch:
        batch.drop_column("alert_threshold_units")
        batch.drop_column("stripe_alert_id")
