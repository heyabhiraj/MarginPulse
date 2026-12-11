"""Tenant isolation (self-serve spec §11): two companies with plans, customers, usage, invoices, deals and audit.

Neither ever sees the other's data, and an id that belongs to the other company answers 404 without touching Stripe.
"""

from types import SimpleNamespace

import pytest

from app.audit import record_audit
from app.models import DealRequest, InvoiceVerification, MarginPolicy
from app.verification import on_invoice_created
from tests.factories import add_calls, ts

P0, P1 = ts("2026-12-10"), ts("2027-01-10")
ACME = "acme-legal-x7k2"


def _deal(db, tenant_id: str, ec, actor: str) -> DealRequest:
    deal = DealRequest(tenant_id=tenant_id, end_customer_id=ec.id, kind="discount",
                       params_json={"percent_off": 10, "duration": "once"}, requested_by=actor,
                       requester_kind="user", status="failed",
                       decision_json={"allowed": True, "last_error": "Stripe rejected the change"})
    db.add(deal)
    db.flush()
    record_audit(db, tenant_id=tenant_id, actor=actor, actor_kind="user", action="deal.failed",
                 subject_type="deal", subject_id=deal.id, details={"end_customer_id": ec.id})
    db.commit()
    return deal


@pytest.fixture()
def world(db, tenant, growth, fake_stripe):
    """Aurva (seeded, minutes) and Acme (self-serve, tokens), each with usage, a verified invoice, a deal and audit."""
    bluefin = tenant.customers["bluefin"]
    acme = growth.customer
    add_calls(db, bluefin, minutes=40_120, cost_micros_per_min=125_000, calls=10, batch_status="sent",
              meter_timestamp=P0 + 3600)
    add_calls(db, acme, minutes=1_030_000, cost_micros_per_min=1, calls=3, batch_status="sent",
              meter_timestamp=P0 + 3600)
    db.get(MarginPolicy, ACME).enforcement_mode = "enforce"
    db.commit()
    fake_stripe.add_draft_invoice("in_aurva_bluefin", "cus_bluefin", 40_140, 421_400, P0, P1)
    fake_stripe.add_draft_invoice("in_acme_one", "cus_acme1", 1_030_000, 205, P0, P1, price_id="price_growth_usage")
    assert on_invoice_created(db, fake_stripe, invoice_id="in_aurva_bluefin", now=P1 + 600).status == "held"
    assert on_invoice_created(db, fake_stripe, invoice_id="in_acme_one", now=P1 + 600).status == "paid"
    aurva_deal = _deal(db, "aurva", bluefin, "finance@aurva.example")
    acme_deal = _deal(db, ACME, acme, "finance@acme.example")
    fake_stripe.calls.clear()
    return SimpleNamespace(
        bluefin=bluefin.id, aurva_inv="in_aurva_bluefin", aurva_deal=aurva_deal.id,
        acme=acme.id, acme_inv="in_acme_one", acme_deal=acme_deal.id,
        aurva_markers=["aurva", "Aurva", "Bluefin", "Lantern", "Northwind", "cus_bluefin", "cus_lantern", "price_std",
                       "price_prem", "in_aurva_bluefin", aurva_deal.id, bluefin.id, *(c.id for c in tenant.customers.values())],
        acme_markers=["acme", "Acme", "cus_acme1", "price_growth", "in_acme_one", acme_deal.id, acme.id],
    )


PATHS = ["/api/v1/plans", "/api/v1/margin/customers", "/api/v1/invoices", "/api/v1/deals", "/api/v1/audit",
         "/api/v1/team"]


def _own_marker(world, tenant: str, path: str) -> str:
    """Something each company must see of its own on `path`, so an empty body can't pass as isolated."""
    own = {
        "acme": {"/api/v1/plans": "price_growth_usage", "/api/v1/margin/customers": "Acme Client One",
                 "/api/v1/invoices": world.acme_inv, "/api/v1/deals": world.acme_deal,
                 "/api/v1/audit": world.acme_inv, "/api/v1/team": "finance@acme.example"},
        "aurva": {"/api/v1/plans": "price_std", "/api/v1/margin/customers": "Bluefin Health",
                  "/api/v1/invoices": world.aurva_inv, "/api/v1/deals": world.aurva_deal,
                  "/api/v1/audit": world.aurva_inv, "/api/v1/team": "finance@aurva.example"},
    }
    return own[tenant][path]


@pytest.mark.parametrize("path", PATHS)
def test_tenant_a_never_sees_tenant_b(api, tenant, selfserve, world, path):
    for login, me, foreign in (("finance@acme.example", "acme", world.aurva_markers),
                               ("finance@aurva.example", "aurva", world.acme_markers)):
        assert api.login(login).status_code == 200
        r = api.get(path)
        assert r.status_code == 200, (login, r.text)
        assert _own_marker(world, me, path) in r.text
        leaked = [m for m in foreign if m in r.text]
        assert leaked == [], f"{login} sees {leaked} on {path}"
        api.post("/api/v1/auth/logout")


@pytest.mark.parametrize("path", PATHS[:4])
def test_api_keys_never_see_the_other_tenant(api, tenant, selfserve, world, path):
    for key, foreign in ((selfserve.api_key, world.aurva_markers), (tenant.api_key, world.acme_markers)):
        r = api.get(path, headers={"X-API-Key": key})
        assert r.status_code == 200
        assert [m for m in foreign if m in r.text] == []


@pytest.mark.parametrize("method,path", [("GET", "/api/v1/margin/customers/{bluefin}"),
                                         ("POST", "/api/v1/invoices/{aurva_inv}/recheck"),
                                         ("POST", "/api/v1/deals/{aurva_deal}/retry")])
def test_cross_tenant_ids_answer_404(api, tenant, selfserve, world, fake_stripe, db, method, path):
    assert api.login("finance@acme.example").status_code == 200
    r = api.request(method, path.format(bluefin=world.bluefin, aurva_inv=world.aurva_inv, aurva_deal=world.aurva_deal))
    assert r.status_code == 404
    assert fake_stripe.calls == []  # nothing ran on any gateway
    db.expire_all()
    assert db.get(InvoiceVerification, world.aurva_inv).status == "held"
    assert db.get(DealRequest, world.aurva_deal).status == "failed"


@pytest.mark.parametrize("method,path", [("GET", "/api/v1/margin/customers/{acme}"),
                                         ("POST", "/api/v1/invoices/{acme_inv}/recheck"),
                                         ("POST", "/api/v1/invoices/{acme_inv}/correct"),
                                         ("POST", "/api/v1/deals/{acme_deal}/retry")])
def test_cross_tenant_ids_answer_404_the_other_way(api, tenant, selfserve, world, fake_stripe, method, path):
    assert api.login("finance@aurva.example").status_code == 200
    r = api.request(method, path.format(acme=world.acme, acme_inv=world.acme_inv, acme_deal=world.acme_deal))
    assert r.status_code == 404
    assert fake_stripe.calls == []
