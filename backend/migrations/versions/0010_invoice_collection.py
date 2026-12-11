"""Invoice collection (self-serve G): how each verified invoice is collected and, for net-30 plans, where it was sent.

`collection_method` mirrors the Stripe invoice ("charge_automatically" | "send_invoice"); existing rows (all card
plans) take the server default. `hosted_invoice_url` and `due_date` are filled once a send-invoice invoice is
finalized and sent (status `sent`).
"""

from alembic import op
import sqlalchemy as sa

revision = "0010_invoice_collection"
down_revision = "0009_usage_ledger"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("invoice_verifications") as batch:
        batch.add_column(sa.Column("collection_method", sa.String(30), nullable=False,
                                   server_default="charge_automatically"))
        batch.add_column(sa.Column("hosted_invoice_url", sa.Text()))
        batch.add_column(sa.Column("due_date", sa.Integer()))


def downgrade() -> None:
    with op.batch_alter_table("invoice_verifications") as batch:
        batch.drop_column("due_date")
        batch.drop_column("hosted_invoice_url")
        batch.drop_column("collection_method")
