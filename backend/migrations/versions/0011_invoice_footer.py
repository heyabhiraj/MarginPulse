"""Verified invoice footer (self-serve A): the footer text MarginPulse wrote to an invoice before finalizing it."""

from alembic import op
import sqlalchemy as sa

revision = "0011_invoice_footer"
down_revision = "0010_invoice_collection"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("invoice_verifications") as batch:
        batch.add_column(sa.Column("footer_text", sa.Text()))


def downgrade() -> None:
    with op.batch_alter_table("invoice_verifications") as batch:
        batch.drop_column("footer_text")
