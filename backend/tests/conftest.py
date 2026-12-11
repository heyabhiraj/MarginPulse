import atexit
import os
import shutil
import tempfile

# Must run before any app import so tests never read the developer's .env, and never migrate or write the developer's
# database (the API lifespan auto-migrates and seeds whatever DATABASE_URL points at; the default is the dev DB).
os.environ["MARGINPULSE_ENV_FILE"] = ""
_APP_DB_DIR = tempfile.mkdtemp(prefix="marginpulse-tests-")
atexit.register(shutil.rmtree, _APP_DB_DIR, ignore_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{_APP_DB_DIR}/app.db"

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.billing import hash_api_key
from app.clock import get_now
from app.config import settings
from app.crypto import encrypt_secret
from app.database import Base, get_db
from app.deps import Principal
from app.gateways import get_gateway, get_optional_gateway, get_platform_gateway
from app.main import app
from app.models import APIKey, DashboardUser, EndCustomer, MarginPolicy, PricingPlan, Tenant
from app.money import Tier, tiers_to_json
from app.security import hash_password
from tests.fakes import FakeStripeGateway
from tests.factories import ts

TEST_PASSWORD = "test-password"
TEST_API_KEY = "aurva-test-key"
TEST_SECRET_KEY = Fernet.generate_key().decode()


@pytest.fixture(autouse=True)
def secret_key(monkeypatch):
    monkeypatch.setattr(settings, "marginpulse_secret_key", TEST_SECRET_KEY)
    return TEST_SECRET_KEY


@pytest.fixture()
def db_engine():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    yield engine
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture()
def db(db_engine):
    session_factory = sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)
    with session_factory() as session:
        yield session


@pytest.fixture()
def fake_stripe():
    return FakeStripeGateway()


@pytest.fixture()
def finance_principal():
    return Principal("aurva", "user", "finance@aurva.example", "finance_admin")


@pytest.fixture()
def tenant(db):
    tid = "aurva"
    db.add(Tenant(id=tid, name="Aurva Voice", source="seeded", usage_unit="minutes"))
    db.add(MarginPolicy(tenant_id=tid, enforcement_mode="enforce", stripe_meter_id="mtr_test"))
    plans = {
        "standard": PricingPlan(
            tenant_id=tid, plan_key="standard", name="Standard", platform_fee_cents=50_000,
            tiers_json=tiers_to_json([Tier(10_000, 120_000), Tier(50_000, 100_000), Tier(None, 90_000)]),
            stripe_platform_price_id="price_platform", stripe_metered_price_id="price_std"),
        "premium": PricingPlan(
            tenant_id=tid, plan_key="premium", name="Premium", platform_fee_cents=50_000,
            tiers_json=tiers_to_json([Tier(10_000, 180_000), Tier(50_000, 160_000), Tier(None, 140_000)]),
            stripe_platform_price_id="price_platform", stripe_metered_price_id="price_prem"),
    }
    db.add_all(plans.values())
    customers = {}
    for name, full_name, country in (("bluefin", "Bluefin Health", "US"), ("lantern", "Lantern Retail", "US"),
                                     ("northwind", "Northwind Insurance", "GB")):
        customers[name] = EndCustomer(
            tenant_id=tid, external_ref=f"cc_{name}", name=full_name, country=country, plan_key="standard",
            stripe_customer_id=f"cus_{name}", stripe_subscription_id=f"sub_{name}",
            period_start=ts("2026-12-10"), period_end=ts("2027-01-10"))
    db.add_all(customers.values())
    db.add(DashboardUser(customer_id=tid, email="finance@aurva.example", role="finance_admin",
                         password_hash=hash_password(TEST_PASSWORD)))
    db.add(DashboardUser(customer_id=tid, email="sales@aurva.example", role="deal_desk",
                         password_hash=hash_password(TEST_PASSWORD)))
    db.add(APIKey(customer_id=tid, key_hash=hash_api_key(TEST_API_KEY), name="Test key"))
    db.commit()
    return SimpleNamespace(tenant_id=tid, customers=customers, plans=plans, api_key=TEST_API_KEY)


SELFSERVE_API_KEY = "acme-test-key"


@pytest.fixture()
def selfserve(db):
    """A self-serve company that registered but has not connected Stripe yet (no stored key)."""
    tid = "acme-legal-x7k2"
    db.add(Tenant(id=tid, name="Acme Legal", source="self_serve", usage_unit="tokens"))
    db.add(MarginPolicy(tenant_id=tid, enforcement_mode="shadow", floor_bps=2500, at_risk_band_bps=500, notice_days=14))
    customer = EndCustomer(
        tenant_id=tid, external_ref="acme_c1", name="Acme Client One", country="US", plan_key="growth",
        stripe_customer_id="cus_acme1", stripe_subscription_id="sub_acme1",
        period_start=ts("2026-12-10"), period_end=ts("2027-01-10"))
    db.add(customer)
    for email in ("finance@acme.example", "ops@acme.example"):
        db.add(DashboardUser(customer_id=tid, email=email, role="finance_admin",
                             password_hash=hash_password(TEST_PASSWORD)))
    db.add(APIKey(customer_id=tid, key_hash=hash_api_key(SELFSERVE_API_KEY), name="Test key"))
    db.commit()
    return SimpleNamespace(tenant_id=tid, api_key=SELFSERVE_API_KEY, customer=customer)


@pytest.fixture()
def growth(db, selfserve):
    """Acme connected with `sk_test_acme` and one synced token plan, Growth: $10/month, then $0.002 per 1K tokens
    up to 1,000,000 tokens and $0.0015 per 1K tokens after that, on meter `mtr_acme`."""
    tid = selfserve.tenant_id
    plan = PricingPlan(
        tenant_id=tid, plan_key="growth", name="Growth", platform_fee_cents=1000,
        tiers_json=tiers_to_json([Tier(1_000_000, 2_000), Tier(None, 1_500)]),
        stripe_platform_price_id="price_growth_fee", stripe_metered_price_id="price_growth_usage",
        stripe_product_id="mp_acme_legal_x7k2_growth")
    db.add(plan)
    db.get(MarginPolicy, tid).stripe_meter_id = "mtr_acme"
    db.commit()
    connect_key(db, tid, "sk_test_acme")
    return SimpleNamespace(tenant_id=tid, api_key=selfserve.api_key, customer=selfserve.customer, plan=plan)


def connect_key(db, tenant_id: str, key: str) -> None:
    """Store a Stripe key for the tenant the way the connect flow does (Fernet-encrypted)."""
    db.get(Tenant, tenant_id).stripe_key_enc = encrypt_secret(key)
    db.commit()


@pytest.fixture()
def api(db_engine, fake_stripe, monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_per_minute", 100_000)
    monkeypatch.setattr(settings, "login_rate_limit_per_minute", 100_000)
    session_factory = sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)

    def override_db():
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_gateway] = lambda: fake_stripe
    app.dependency_overrides[get_optional_gateway] = lambda: fake_stripe
    app.dependency_overrides[get_platform_gateway] = lambda: fake_stripe
    app.dependency_overrides[get_now] = lambda: datetime(2026, 12, 20, tzinfo=timezone.utc)
    with TestClient(app, client=(f"test-{uuid4()}", 1234)) as test_client:
        test_client.login = lambda email, password=TEST_PASSWORD: test_client.post(
            "/api/v1/auth/login", json={"email": email, "password": password})
        yield test_client
    app.dependency_overrides.clear()
