"""Create the Stripe catalog and (optionally) seed the demo world. Test-mode keys only; prints ids only.

Run: cd backend && ../.venv/bin/python -m scripts.stripe_bootstrap [--seed-demo] [--mode shadow|enforce] [--tenant aurva]
"""
import argparse
import sys
import time
from pathlib import Path

from app.catalog import PLAN_SPECS, PLATFORM_LOOKUP_KEY, ensure_catalog, seed_demo
from app.config import settings
from app.database import SessionLocal
from app.models import MarginPolicy, PricingPlan
from app.stripe_gateway import LiveStripeGateway


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed-demo", action="store_true")
    parser.add_argument("--mode", choices=["shadow", "enforce"], default="shadow")
    parser.add_argument("--tenant", default="aurva")
    args = parser.parse_args(argv)

    key = settings.stripe_secret_key or ""
    if not key.startswith(("sk_test_", "rk_test_")):
        print("Refusing to run: STRIPE_SECRET_KEY must be a test-mode key (sk_test_ or rk_test_).", file=sys.stderr)
        return 1

    if settings.auto_migrate:
        from alembic import command
        from alembic.config import Config
        root = Path(__file__).resolve().parents[1]
        cfg = Config(str(root / "alembic.ini"))
        cfg.set_main_option("script_location", str(root / "migrations"))
        command.upgrade(cfg, "head")

    gateway = LiveStripeGateway(key, settings.stripe_api_version)
    with SessionLocal() as db:
        ensure_catalog(db, gateway, tenant_id=args.tenant, mode=args.mode)
        policy = db.get(MarginPolicy, args.tenant)
        print(f"meter: {policy.stripe_meter_id}")
        std = db.get(PricingPlan, (args.tenant, "standard"))
        print(f"price {PLATFORM_LOOKUP_KEY}: {std.stripe_platform_price_id}")
        for spec in PLAN_SPECS.values():
            plan = db.get(PricingPlan, (args.tenant, spec.plan_key))
            print(f"price {spec.lookup_key}: {plan.stripe_metered_price_id}")
        if args.seed_demo:
            customers = seed_demo(db, gateway, tenant_id=args.tenant, now=int(time.time()))
            print(f"clock: {customers[0].stripe_clock_id}")
            for c in customers:
                print(f"customer {c.external_ref}: {c.stripe_customer_id} subscription: {c.stripe_subscription_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
