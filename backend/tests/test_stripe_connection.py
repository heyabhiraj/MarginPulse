import logging

import pytest
import stripe
from sqlalchemy import select

from app import stripe_gateway
from app.crypto import decrypt_secret
from app.gateways import get_gateway
from app.main import app
from app.models import AuditEvent, Tenant
from app.stripe_gateway import AccountUnavailable, InvalidStripeKey
from tests.conftest import TEST_PASSWORD

TEST_MODE = "MarginPulse only accepts test-mode keys."
MALFORMED = "Paste a Stripe secret key (sk_test_…) or restricted key (rk_test_…)."
GOOD = "sk_test_51Habcdefghijkl"


@pytest.fixture(autouse=True)
def fake_builds(monkeypatch, fake_stripe):
    monkeypatch.setattr(stripe_gateway, "build_gateway", lambda key: fake_stripe)


@pytest.fixture()
def fake(fake_stripe):
    return fake_stripe


def put_key(api, key, **extra):
    assert api.login("finance@acme.example").status_code == 200
    return api.put("/api/v1/stripe/connection", json={"api_key": key, **extra})


@pytest.mark.parametrize("key", ["sk_live_51Habcdefghijkl", "rk_live_51Habcdefghijkl", "pk_live_51Habc"])
def test_live_key_rejected(api, selfserve, key, db):
    r = put_key(api, key)
    assert r.status_code == 400 and r.json()["error"]["message"] == TEST_MODE
    assert db.get(Tenant, selfserve.tenant_id).stripe_key_enc is None


def test_malformed_key_rejected(api, selfserve):
    r = put_key(api, "hello")
    assert r.status_code == 400 and r.json()["error"]["message"] == MALFORMED


def test_connect_stores_encrypted_key_and_returns_account(api, selfserve, db, fake):
    fake.account = {"id": "acct_1Acme", "name": "Acme Legal", "livemode": False}
    r = put_key(api, GOOD)
    assert set(r.json()) == {"account_id", "account_name", "connected_at"} and r.json()["account_id"] == "acct_1Acme"
    t = db.get(Tenant, selfserve.tenant_id)
    assert decrypt_secret(t.stripe_key_enc) == GOOD and "sk_test" not in r.text
    assert t.event_cursor.endswith(":")
    got = api.get("/api/v1/stripe/connection").json()
    assert got["connected"] is True and got["account_name"] == "Acme Legal" and "sk_test" not in str(got)


def test_restricted_key_without_account_read_falls_back(api, selfserve, fake):
    fake.account_error = AccountUnavailable()
    r = put_key(api, "rk_test_51Habcdefghijkl", account_label="Acme sandbox")
    assert r.json()["account_id"] is None and r.json()["account_name"] == "Acme sandbox"
    assert ("check_access", {}) in fake.calls


def test_rejected_key_returns_400_without_echo(api, selfserve, fake, caplog):
    fake.account_error = InvalidStripeKey()
    with caplog.at_level(logging.DEBUG):
        r = put_key(api, GOOD)
    assert r.status_code == 400 and r.json()["error"]["message"] == "Stripe rejected this key."
    assert GOOD not in r.text and GOOD not in caplog.text


def test_livemode_account_rejected(api, selfserve, fake, db):
    fake.account = {"id": "acct_x", "name": None, "livemode": True}
    r = put_key(api, GOOD)
    assert r.status_code == 400 and r.json()["error"]["message"] == TEST_MODE
    assert db.get(Tenant, selfserve.tenant_id).stripe_key_enc is None


def test_connect_requires_finance_admin(api, tenant):
    assert api.login("sales@aurva.example").status_code == 200
    assert api.put("/api/v1/stripe/connection", json={"api_key": GOOD}).status_code == 403


def test_seeded_tenant_cannot_connect_a_key(api, tenant, db, fake):
    # Ruling S-3: a stray click on stage must not move Aurva off the platform Stripe key.
    assert api.login("finance@aurva.example").status_code == 200
    r = api.put("/api/v1/stripe/connection", json={"api_key": GOOD})
    assert r.status_code == 409
    assert r.json()["error"]["message"] == "The demo company uses the platform Stripe account."
    assert db.get(Tenant, "aurva").stripe_key_enc is None
    assert fake.calls == []  # the key never reaches Stripe
    assert not db.scalars(select(AuditEvent).where(AuditEvent.action == "stripe.connected")).all()


def test_disconnect_clears_key(api, selfserve, db):
    put_key(api, GOOD)
    app.dependency_overrides.pop(get_gateway)  # run the real per-tenant resolution
    assert api.delete("/api/v1/stripe/connection").json() == {"connected": False}
    assert api.get("/api/v1/stripe/connection").json()["connected"] is False
    assert db.get(Tenant, selfserve.tenant_id).stripe_key_enc is None
    assert api.post("/api/v1/setup/sync-stripe").status_code == 409


def test_audit_never_contains_key(api, selfserve, db):
    put_key(api, GOOD)
    api.delete("/api/v1/stripe/connection")
    events = db.scalars(select(AuditEvent).where(AuditEvent.tenant_id == selfserve.tenant_id)).all()
    assert {"stripe.connected", "stripe.disconnected"} <= {e.action for e in events}
    assert all("sk_test" not in str(e.details_json) for e in events)


def test_setup_status_stripe_check_for_selfserve(api, selfserve):
    assert api.login("finance@acme.example").status_code == 200
    check = api.get("/api/v1/setup/status").json()["checks"][0]
    assert check["key"] == "stripe" and check["ok"] is False and check["detail"] == "Connect your Stripe test key"


UNREACHABLE = "Stripe didn't answer. Try again."


@pytest.mark.parametrize("error", [
    lambda: stripe.APIConnectionError("Network error talking to Stripe with sk_test_51Habcdefghijkl"),
    lambda: stripe.RateLimitError("Too many requests for sk_test_51Habcdefghijkl"),
    lambda: stripe.APIError("Something went wrong on Stripe's end (sk_test_51Habcdefghijkl)"),
])
def test_stripe_not_answering_is_502_without_key_text(api, selfserve, fake, db, caplog, error):
    fake.account_error = error()
    with caplog.at_level(logging.DEBUG):
        r = put_key(api, GOOD)
    assert r.status_code == 502 and r.json()["error"]["message"] == UNREACHABLE
    assert "sk_test" not in r.text and GOOD not in caplog.text
    assert db.get(Tenant, selfserve.tenant_id).stripe_key_enc is None


def test_restricted_key_check_not_answering_is_502(api, selfserve, fake, db):
    fake.account_error = AccountUnavailable()
    fake.access_error = stripe.APIConnectionError("Network error")
    r = put_key(api, "rk_test_51Habcdefghijkl")
    assert r.status_code == 502 and r.json()["error"]["message"] == UNREACHABLE
    assert db.get(Tenant, selfserve.tenant_id).stripe_key_enc is None


RECONNECT_COPY = "Reconnect your Stripe key in onboarding."


@pytest.fixture()
def no_status_cache(monkeypatch):
    from app.routers import setup as setup_router
    monkeypatch.setattr(setup_router, "_stripe_checks", {})


def test_setup_status_for_selfserve_with_a_rejected_key_says_reconnect(api, selfserve, fake, db, no_status_cache):
    from tests.conftest import connect_key
    connect_key(db, selfserve.tenant_id, GOOD)
    fake.account_error = InvalidStripeKey()
    assert api.login("finance@acme.example").status_code == 200
    check = api.get("/api/v1/setup/status").json()["checks"][0]
    assert check == {"key": "stripe", "ok": False, "detail": RECONNECT_COPY}


def test_setup_status_for_selfserve_with_an_unreadable_key_says_reconnect(api, selfserve, db, no_status_cache):
    from app.gateways import get_optional_gateway
    db.get(Tenant, selfserve.tenant_id).stripe_key_enc = "not-a-fernet-token"
    db.commit()
    app.dependency_overrides.pop(get_optional_gateway)  # the real resolution: the key can't be decrypted
    assert api.login("finance@acme.example").status_code == 200
    check = api.get("/api/v1/setup/status").json()["checks"][0]
    assert check == {"key": "stripe", "ok": False, "detail": RECONNECT_COPY}



def test_connect_without_a_server_secret_key_answers_503_not_a_crash(api, selfserve, db, fake, monkeypatch):
    """No MARGINPULSE_SECRET_KEY: the key can't be stored. Say so (503) instead of a 500 ("Request failed")."""
    from app.config import settings
    monkeypatch.setattr(settings, "marginpulse_secret_key", None)
    r = put_key(api, GOOD)
    assert r.status_code == 503 and "MARGINPULSE_SECRET_KEY" in r.json()["error"]["message"]
    assert db.get(Tenant, selfserve.tenant_id).stripe_key_enc is None
