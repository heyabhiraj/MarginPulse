import pytest
from alembic import command
from alembic.config import Config
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from app.catalog import ensure_catalog
from app.config import Settings, settings
from app.crypto import SecretKeyMissing, SecretUnreadable, decrypt_secret, encrypt_secret
from app.models import Tenant
from app.tenants import ensure_tenant

SECURE_PRODUCTION = dict(
    app_env="production",
    auto_migrate=False,
    database_url="postgresql+psycopg://user:strong-password@db/marginpulse",
    demo_api_key="mp_production_key_value",
    demo_password="production-password-value",
    session_secret="a-production-session-secret-that-is-long-enough",
    cookie_secure=True,
    dashboard_origin="https://dashboard.example",
)


def _migration_db(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path/'tenants.db'}"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    monkeypatch.setattr("app.config.settings.database_url", url)
    return cfg, create_engine(url)


def test_migration_0007_backfills_tenants(tmp_path, monkeypatch):
    cfg, engine = _migration_db(tmp_path, monkeypatch)
    command.upgrade(cfg, "0006_margin_guard")
    now = "2026-12-01 00:00:00.000000"  # SQLite DateTime storage format (raw SQL, no adapter)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO dashboard_users (customer_id, email, password_hash, role, session_version, "
                          "created_at) VALUES ('aurva', 'finance@aurva.example', 'h', 'finance_admin', 0, :now)"),
                     {"now": now})
        conn.execute(text("INSERT INTO api_keys (customer_id, key_hash, name, created_at) "
                          "VALUES ('legacy', :key_hash, 'Legacy key', :now)"), {"key_hash": "k" * 64, "now": now})
        conn.execute(text("INSERT INTO end_customers (id, tenant_id, external_ref, name, country, plan_key, "
                          "stripe_customer_id, stripe_subscription_id, period_start, period_end, created_at) "
                          "VALUES ('ec1', 'aurva', 'cc_bluefin', 'Bluefin Health', 'US', 'standard', 'cus_b', "
                          "'sub_b', 0, 1, :now)"), {"now": now})
    command.upgrade(cfg, "head")
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT id, name, source, usage_unit, stripe_key_enc, created_at FROM tenants")).all()
    engine.dispose()
    assert {(r.id, r.source, r.usage_unit) for r in rows} == {("aurva", "seeded", "minutes"),
                                                              ("legacy", "seeded", "minutes")}
    assert all(r.name == r.id and r.stripe_key_enc is None and r.created_at is not None for r in rows)


def test_migration_0007_downgrade_roundtrip(tmp_path, monkeypatch):
    cfg, engine = _migration_db(tmp_path, monkeypatch)
    command.upgrade(cfg, "head")
    assert "tenants" in inspect(engine).get_table_names()
    command.downgrade(cfg, "0006_margin_guard")
    assert "tenants" not in inspect(engine).get_table_names()
    command.upgrade(cfg, "head")
    assert "tenants" in inspect(engine).get_table_names()
    engine.dispose()


def test_encrypt_roundtrip_hides_key():
    enc = encrypt_secret("sk_test_abc123XYZ")
    assert "sk_test" not in enc and decrypt_secret(enc) == "sk_test_abc123XYZ"


def test_missing_secret_key_raises(monkeypatch):
    enc = encrypt_secret("sk_test_abc123XYZ")
    for missing in (None, ""):
        monkeypatch.setattr(settings, "marginpulse_secret_key", missing)
        with pytest.raises(SecretKeyMissing):
            encrypt_secret("sk_test_abc123XYZ")
        with pytest.raises(SecretKeyMissing):
            decrypt_secret(enc)


def test_rotated_secret_key_cannot_decrypt(monkeypatch):
    enc = encrypt_secret("sk_test_abc123XYZ")
    monkeypatch.setattr(settings, "marginpulse_secret_key", Fernet.generate_key().decode())
    with pytest.raises(SecretUnreadable) as excinfo:
        decrypt_secret(enc)
    assert "sk_test" not in str(excinfo.value) and enc not in str(excinfo.value)


def test_ensure_catalog_creates_seeded_tenant_row(db, fake_stripe):
    ensure_catalog(db, fake_stripe, tenant_id="aurva")
    t = db.get(Tenant, "aurva")
    assert (t.source, t.usage_unit, t.stripe_key_enc) == ("seeded", "minutes", None)


def test_ensure_catalog_names_the_demo_tenant(db, fake_stripe, monkeypatch):
    monkeypatch.setattr(settings, "demo_customer_id", "aurva")
    ensure_catalog(db, fake_stripe, tenant_id="aurva")
    ensure_catalog(db, fake_stripe, tenant_id="t2")
    assert db.get(Tenant, "aurva").name == "Aurva Voice"
    assert db.get(Tenant, "t2").name == "t2"


def test_ensure_tenant_is_idempotent_and_keeps_source_and_unit(db):
    db.add(Tenant(id="acme", name="Acme", source="self_serve", usage_unit=None))
    db.commit()
    first = ensure_tenant(db, "acme")
    again = ensure_tenant(db, "acme", source="seeded", usage_unit="minutes")
    assert first is again and (again.source, again.usage_unit, again.name) == ("self_serve", None, "Acme")
    pending = ensure_tenant(db, "newco", name="NewCo")
    assert ensure_tenant(db, "newco") is pending  # not yet flushed: still one row
    db.commit()
    assert db.query(Tenant).count() == 2


def test_initialize_database_creates_demo_tenant(db_engine, monkeypatch):
    from app import main
    monkeypatch.setattr(settings, "auto_migrate", False)
    monkeypatch.setattr(settings, "demo_customer_id", "aurva")
    monkeypatch.setattr(main, "SessionLocal", sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False))
    main.initialize_database()
    main.initialize_database()
    with main.SessionLocal() as db:
        t = db.get(Tenant, "aurva")
        assert (t.name, t.source, t.usage_unit) == ("Aurva Voice", "seeded", "minutes")
        assert db.query(Tenant).count() == 1


def test_production_requires_marginpulse_secret_key():
    with pytest.raises(ValueError, match="MARGINPULSE_SECRET_KEY"):
        Settings(**SECURE_PRODUCTION, marginpulse_secret_key=None)
    with pytest.raises(ValueError, match="MARGINPULSE_SECRET_KEY"):
        Settings(**SECURE_PRODUCTION, marginpulse_secret_key="")
    ok = Settings(**SECURE_PRODUCTION, marginpulse_secret_key=Fernet.generate_key().decode())
    assert ok.app_env == "production"
