import re

from fastapi import Depends

from app.audit import AuditEvent
from app.config import settings
from app.deps import require_feature
from app.main import app
from app.models import DashboardUser, MarginPolicy
from app.security import hash_password
from tests.conftest import TEST_PASSWORD
from tests.factories import add_calls


def test_register_creates_tenant_user_policy_and_session(api, db):
    r = api.post("/api/v1/auth/register", json={"company_name": "Acme Legal", "email": "Finance@Acme.example", "password": "correct-horse"})
    assert r.status_code == 200 and r.json()["user"]["email"] == "finance@acme.example"
    assert re.fullmatch(r"acme-legal-[a-z0-9]{4}", r.json()["user"]["customer_id"])
    me = api.get("/api/v1/auth/me").json()
    assert me["role"] == "finance_admin" and me["tenant"]["source"] == "self_serve" and me["tenant"]["usage_unit"] is None
    p = db.get(MarginPolicy, me["customer_id"])
    assert (p.enforcement_mode, p.floor_bps, p.at_risk_band_bps, p.notice_days) == ("shadow", 2500, 500, 14)


def test_register_rejects_whitespace_only_company_name(api, db):
    r = api.post("/api/v1/auth/register", json={"company_name": "  \t ", "email": "a@acme.example", "password": "correct-horse"})
    assert r.status_code == 422
    assert db.query(DashboardUser).filter_by(email="a@acme.example").first() is None


def test_register_strips_the_company_name(api, db):
    r = api.post("/api/v1/auth/register", json={"company_name": "  Acme Legal  ", "email": "a@acme.example", "password": "correct-horse"})
    assert r.status_code == 200
    assert api.get("/api/v1/auth/me").json()["tenant"]["name"] == "Acme Legal"


def test_register_rejects_short_password(api):
    r = api.post("/api/v1/auth/register", json={"company_name": "Acme", "email": "a@acme.example", "password": "short-pw1"})
    assert r.status_code == 422


def test_register_rejects_duplicate_email(api, tenant):
    r = api.post("/api/v1/auth/register", json={"company_name": "Acme", "email": "finance@aurva.example", "password": "correct-horse"})
    assert r.status_code == 409
    assert "An account with this email already exists." in r.text


def test_register_is_rate_limited_like_login(api, monkeypatch):
    monkeypatch.setattr(settings, "login_rate_limit_per_minute", 2)
    codes = [api.post("/api/v1/auth/register", json={"company_name": f"Co {i}", "email": f"u{i}@co.example", "password": "correct-horse"}).status_code
             for i in range(3)]
    assert codes == [200, 200, 429]


def test_team_add_returns_temporary_password_once(api, tenant):
    api.login("finance@aurva.example")
    r = api.post("/api/v1/team", json={"email": "ops@aurva.example", "role": "finance_admin"})
    assert r.status_code == 201 and len(r.json()["temporary_password"]) >= 16
    members = api.get("/api/v1/team").json()["members"]
    assert len(members) == 3 and all(set(m) == {"email", "role", "created_at"} for m in members)
    assert api.login("ops@aurva.example", r.json()["temporary_password"]).status_code == 200


def test_team_add_response_is_never_cached(api, tenant):
    api.login("finance@aurva.example")
    r = api.post("/api/v1/team", json={"email": "ops@aurva.example", "role": "finance_admin"})
    assert r.status_code == 201 and r.headers["cache-control"] == "no-store"


def test_team_add_requires_finance_admin(api, tenant):
    api.login("sales@aurva.example")
    assert api.post("/api/v1/team", json={"email": "x@aurva.example", "role": "deal_desk"}).status_code == 403


def test_team_add_duplicate_email(api, tenant):
    api.login("finance@aurva.example")
    assert api.post("/api/v1/team", json={"email": "sales@aurva.example", "role": "deal_desk"}).status_code == 409


def test_team_audit_never_contains_password(api, tenant, db):
    api.login("finance@aurva.example")
    pw = api.post("/api/v1/team", json={"email": "ops@aurva.example", "role": "finance_admin"}).json()["temporary_password"]
    rows = db.query(AuditEvent).all()
    assert any(e.action == "team.member_added" for e in rows)
    assert all(pw not in str(e.details_json) for e in rows)


def test_new_teammate_can_approve_override(api, tenant, db):
    add_calls(db, tenant.customers["bluefin"], minutes=40_120, cost_micros_per_min=125_000, calls=40)
    api.login("finance@aurva.example")
    deal = api.post("/api/v1/deals", json={"end_customer_id": tenant.customers["bluefin"].id, "kind": "discount",
                                           "percent_off": 10, "duration": "forever"}).json()
    assert api.post(f"/api/v1/deals/{deal['id']}/override-request").json()["status"] == "override_pending"
    pw = api.post("/api/v1/team", json={"email": "ops@aurva.example", "role": "finance_admin"}).json()["temporary_password"]
    assert api.login("ops@aurva.example", pw).status_code == 200
    r = api.post(f"/api/v1/deals/{deal['id']}/approve", json={"reason": "Strategic renewal"})
    assert r.status_code == 200 and r.json()["status"] == "overridden"


def test_me_reports_seeded_aurva(api, tenant):
    api.login("finance@aurva.example")
    me = api.get("/api/v1/auth/me").json()
    assert (me["email"], me["customer_id"], me["role"]) == ("finance@aurva.example", "aurva", "finance_admin")
    t = me["tenant"]
    assert (t["id"], t["source"], t["usage_unit"]) == ("aurva", "seeded", "minutes")
    assert set(t["features"]) == {"cancel_at_source", "usage_alerts", "quotes"}
    assert all(isinstance(v, bool) for v in t["features"].values())


def test_require_feature_404_when_flag_off(api, tenant, monkeypatch):
    app.add_api_route("/api/v1/_probe_quotes", lambda: {"ok": True}, dependencies=[Depends(require_feature("quotes"))])
    try:
        api.login("finance@aurva.example")
        monkeypatch.setattr(settings, "feature_quotes", False)
        assert api.get("/api/v1/_probe_quotes").status_code == 404
    finally:
        app.router.routes[:] = [r for r in app.router.routes if getattr(r, "path", "") != "/api/v1/_probe_quotes"]
