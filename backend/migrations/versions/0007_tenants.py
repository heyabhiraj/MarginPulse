"""Tenants: one row per company, holding its encrypted Stripe key, usage unit and event cursor.

Back-fills a seeded row (unit minutes) for every tenant id already present in the database.
"""

from datetime import datetime, timezone

from alembic import op
import sqlalchemy as sa

revision = "0007_tenants"
down_revision = "0006_margin_guard"
branch_labels = None
depends_on = None

EXISTING_TENANT_IDS = """
SELECT customer_id FROM dashboard_users
UNION SELECT customer_id FROM api_keys
UNION SELECT tenant_id FROM margin_policies
UNION SELECT tenant_id FROM end_customers
UNION SELECT tenant_id FROM pricing_plans
UNION SELECT tenant_id FROM calls
"""


def upgrade() -> None:
    tenants = op.create_table(
        "tenants",
        sa.Column("id", sa.String(100), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("stripe_key_enc", sa.Text()),
        sa.Column("stripe_account_id", sa.String(100)),
        sa.Column("stripe_account_name", sa.String(200)),
        sa.Column("stripe_connected_at", sa.DateTime(timezone=True)),
        sa.Column("usage_unit", sa.String(20)),
        sa.Column("unit_label", sa.String(50)),
        sa.Column("event_cursor", sa.String(200)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    ids = sorted({row[0] for row in op.get_bind().execute(sa.text(EXISTING_TENANT_IDS)) if row[0]})
    if ids:
        now = datetime.now(timezone.utc)
        op.bulk_insert(tenants, [{"id": tid, "name": tid, "source": "seeded", "usage_unit": "minutes",
                                  "created_at": now} for tid in ids])


def downgrade() -> None:
    op.drop_table("tenants")
