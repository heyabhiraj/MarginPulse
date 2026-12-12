"""Cost-weighted billing: per-plan billing basis and target margin."""

from alembic import op
import sqlalchemy as sa

revision = "0014_weighted_billing"
down_revision = "0013_deal_quotes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("pricing_plans") as batch:
        batch.add_column(sa.Column("billing_basis", sa.String(20), nullable=False, server_default="flat"))
        batch.add_column(sa.Column("target_margin_bps", sa.Integer()))


def downgrade() -> None:
    with op.batch_alter_table("pricing_plans") as batch:
        batch.drop_column("target_margin_bps")
        batch.drop_column("billing_basis")
