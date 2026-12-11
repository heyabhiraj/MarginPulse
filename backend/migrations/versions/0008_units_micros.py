"""Units and micros tiers: tier prices move from cents per minute to micros per display unit.

Rewrites every plan's `tiers_json` from `unit_amount_cents` to `unit_amount_micros` (x 10,000) and adds the plan
columns for collection, product, version and archived prices. Upgrade refuses a tier price that is not a whole
number of cents (before any change). Downgrade converts back and refuses a tier price that is not a whole number of
cents, and any plan of a tenant whose unit is not minutes (a per-1,000-tokens price read back as cents per minute
would bill 1,000x).
"""

from alembic import op
import sqlalchemy as sa

revision = "0008_units_micros"
down_revision = "0007_tenants"
branch_labels = None
depends_on = None

MICROS_PER_CENT = 10_000  # frozen here: a migration must not change if app.money does

plans = sa.table(
    "pricing_plans",
    sa.column("tenant_id", sa.String),
    sa.column("plan_key", sa.String),
    sa.column("tiers_json", sa.JSON),
)


tenants = sa.table(
    "tenants",
    sa.column("id", sa.String),
    sa.column("usage_unit", sa.String),
)


def _whole_cents(value) -> int:
    if isinstance(value, bool) or not (isinstance(value, int) or (isinstance(value, float) and value.is_integer())):
        raise ValueError(f"cannot upgrade: tier price {value!r} is not a whole number of cents")
    return int(value)


def _to_micros(tier: dict) -> dict:
    if "unit_amount_cents" not in tier:  # already micros
        return tier
    return {"up_to": tier["up_to"], "unit_amount_micros": _whole_cents(tier["unit_amount_cents"]) * MICROS_PER_CENT}


def _to_cents(tier: dict) -> dict:
    if "unit_amount_micros" not in tier:  # already cents
        return tier
    micros = int(tier["unit_amount_micros"])
    if micros % MICROS_PER_CENT:
        raise ValueError(f"cannot downgrade: tier price {micros} micros is not a multiple of 10,000 (whole cents)")
    return {"up_to": tier["up_to"], "unit_amount_cents": micros // MICROS_PER_CENT}


def _converted_tiers(convert) -> list[tuple[str, str, list]]:
    """Every plan whose tiers change, converted in full before anything is written: a tier that cannot be converted
    raises while the table is still untouched."""
    rows = op.get_bind().execute(sa.select(plans.c.tenant_id, plans.c.plan_key, plans.c.tiers_json)).all()
    return [(tenant_id, plan_key, new) for tenant_id, plan_key, tiers in rows
            if (new := [convert(t) for t in tiers or []]) != tiers]


def _write_tiers(changed: list[tuple[str, str, list]]) -> None:
    bind = op.get_bind()
    for tenant_id, plan_key, new in changed:
        bind.execute(plans.update()
                     .where(plans.c.tenant_id == tenant_id, plans.c.plan_key == plan_key)
                     .values(tiers_json=new))


def _refuse_non_minutes_plans() -> None:
    units = op.get_bind().execute(
        sa.select(tenants.c.id, tenants.c.usage_unit)
        .where(tenants.c.id.in_(sa.select(plans.c.tenant_id)), tenants.c.usage_unit.is_not(None),
               tenants.c.usage_unit != "minutes")).all()
    if units:
        found = ", ".join(f"{tid} ({unit})" for tid, unit in sorted(units))
        raise ValueError(f"cannot downgrade: plans of tenants priced in other units than minutes: {found}")


def upgrade() -> None:
    changed = _converted_tiers(_to_micros)  # raises before any column is added
    with op.batch_alter_table("pricing_plans") as batch:
        batch.add_column(sa.Column("collection_method", sa.String(30), nullable=False,
                                   server_default="charge_automatically"))
        batch.add_column(sa.Column("days_until_due", sa.Integer()))
        batch.add_column(sa.Column("stripe_product_id", sa.String(100)))
        batch.add_column(sa.Column("version", sa.Integer(), nullable=False, server_default="1"))
        batch.add_column(sa.Column("previous_prices", sa.JSON()))
    _write_tiers(changed)


def downgrade() -> None:
    _refuse_non_minutes_plans()  # these raise before any column is dropped
    _write_tiers(_converted_tiers(_to_cents))
    with op.batch_alter_table("pricing_plans") as batch:
        batch.drop_column("previous_prices")
        batch.drop_column("version")
        batch.drop_column("stripe_product_id")
        batch.drop_column("days_until_due")
        batch.drop_column("collection_method")
