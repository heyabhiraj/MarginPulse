"""Usage ledger: unit, raw quantity and per-component costs on `calls`.

Voice rows are back-filled with unit "minutes" and raw_quantity = duration_seconds. `costs_json` stays NULL for
them, so their chain payload (and hash) is exactly what it was before this migration.
"""

from alembic import op
import sqlalchemy as sa

revision = "0009_usage_ledger"
down_revision = "0008_units_micros"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("calls") as batch:
        batch.add_column(sa.Column("unit", sa.String(20)))
        batch.add_column(sa.Column("raw_quantity", sa.BigInteger()))
        batch.add_column(sa.Column("costs_json", sa.JSON()))
    op.execute("UPDATE calls SET unit = 'minutes', raw_quantity = duration_seconds")


def downgrade() -> None:
    with op.batch_alter_table("calls") as batch:
        batch.drop_column("costs_json")
        batch.drop_column("raw_quantity")
        batch.drop_column("unit")
