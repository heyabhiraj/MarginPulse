from app.models import DealRequest, DashboardUser
from app.security import hash_password
from tests.conftest import TEST_PASSWORD
from tests.factories import add_calls, ts


def seed(db, tenant):
    add_calls(db, tenant.customers["bluefin"], minutes=40_120, cost_micros_per_min=125_000, calls=40)
    add_calls(db, tenant.customers["lantern"], minutes=60_050, cost_micros_per_min=45_000, calls=50)


def discount(api, ec, pct, duration="forever"):
    return api.post("/api/v1/deals", json={"end_customer_id": ec.id, "kind": "discount", "percent_off": pct, "duration": duration})


def test_blocked_discount_never_reaches_stripe(api, tenant, db, fake_stripe):
    seed(db, tenant); api.login("sales@aurva.example")
    body = discount(api, tenant.customers["bluefin"], 10).json()
    assert body["status"] == "blocked" and body["decision"]["min_price_micros_per_min"] == 166_667
    assert not [n for n, _ in fake_stripe.calls if n in ("create_coupon", "apply_coupon")]


def test_allowed_discount_is_applied_idempotently(api, tenant, db, fake_stripe):
    seed(db, tenant); api.login("sales@aurva.example")
    body = discount(api, tenant.customers["lantern"], 30).json()
    coupon = [k for n, k in fake_stripe.calls if n == "create_coupon"][0]
    assert body["status"] == "applied" and coupon["idempotency_key"] == body["id"] and coupon["percent_off"] == 30


def test_shadow_mode_applies_but_records_would_block(api, tenant, db, fake_stripe):
    from app.models import MarginPolicy
    seed(db, tenant); db.get(MarginPolicy, "aurva").enforcement_mode = "shadow"; db.commit()
    api.login("sales@aurva.example")
    assert discount(api, tenant.customers["bluefin"], 10).json()["status"] == "would_block"
    assert any(n == "apply_coupon" for n, _ in fake_stripe.calls)


def test_reprice_uses_customer_clock_time(api, tenant, db, fake_stripe):
    seed(db, tenant); fake_stripe.now = ts("2026-12-10"); api.login("finance@aurva.example")
    body = api.post("/api/v1/deals", json={"end_customer_id": tenant.customers["bluefin"].id, "kind": "reprice", "plan_key": "premium"}).json()
    assert body["status"] == "applied" and body["effective_at"] == ts("2027-01-10") and body["notice_due_at"] == ts("2026-12-27")


def test_override_rules(api, tenant, db, fake_stripe):
    seed(db, tenant); api.login("finance@aurva.example")
    deal = discount(api, tenant.customers["bluefin"], 10).json()
    api.post(f"/api/v1/deals/{deal['id']}/override-request")
    assert api.post(f"/api/v1/deals/{deal['id']}/approve", json={"reason": "Strategic renewal"}).status_code == 403  # same person
    api.login("sales@aurva.example")
    assert api.post(f"/api/v1/deals/{deal['id']}/approve", json={"reason": "Strategic renewal"}).status_code == 403  # not finance admin


def test_evaluate_writes_nothing(api, tenant, db):
    seed(db, tenant); api.login("sales@aurva.example")
    r = api.post("/api/v1/deals/evaluate", json={"end_customer_id": tenant.customers["bluefin"].id, "kind": "discount", "percent_off": 10})
    assert r.json()["allowed"] is False and db.query(DealRequest).count() == 0


def test_invalid_percent_rejected(api, tenant):
    api.login("sales@aurva.example")
    assert discount(api, tenant.customers["lantern"], 0).status_code == 422
    assert discount(api, tenant.customers["lantern"], 101).status_code == 422


def _blocked_override_pending(api, tenant, db):
    seed(db, tenant); api.login("sales@aurva.example")
    deal = discount(api, tenant.customers["bluefin"], 10).json()
    assert api.post(f"/api/v1/deals/{deal['id']}/override-request").json()["status"] == "override_pending"
    db.add(DashboardUser(customer_id=tenant.tenant_id, email="finance2@aurva.example", role="finance_admin",
                         password_hash=hash_password(TEST_PASSWORD)))
    db.commit()
    return deal


def test_second_finance_admin_approves_with_once_coupon(api, tenant, db, fake_stripe):
    deal = _blocked_override_pending(api, tenant, db)
    api.login("finance2@aurva.example")
    r = api.post(f"/api/v1/deals/{deal['id']}/approve", json={"reason": "Strategic renewal"})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "overridden" and body["approver"] == "finance2@aurva.example"
    assert body["override_reason"] == "Strategic renewal"
    coupon = [k for n, k in fake_stripe.calls if n == "create_coupon"][0]
    assert coupon["duration"] == "once" and coupon["idempotency_key"] == deal["id"]
    assert any(n == "apply_coupon" for n, _ in fake_stripe.calls)


def test_short_reason_rejected(api, tenant, db, fake_stripe):
    deal = _blocked_override_pending(api, tenant, db)
    api.login("finance2@aurva.example")
    assert api.post(f"/api/v1/deals/{deal['id']}/approve", json={"reason": "too short"}).status_code == 422
    assert not [n for n, _ in fake_stripe.calls if n == "create_coupon"]


def test_gateway_failure_marks_failed_and_502(api, tenant, db, fake_stripe):
    seed(db, tenant); api.login("sales@aurva.example")
    fake_stripe.fail_next["create_coupon"] = RuntimeError("boom")
    r = discount(api, tenant.customers["lantern"], 30)
    assert r.status_code == 502
    deal = db.query(DealRequest).one()
    db.refresh(deal)
    assert deal.status == "failed"


def test_list_deals_and_override_guards(api, tenant, db):
    seed(db, tenant); api.login("sales@aurva.example")
    ok = discount(api, tenant.customers["lantern"], 30).json()
    assert api.post(f"/api/v1/deals/{ok['id']}/override-request").status_code == 409
    blocked = discount(api, tenant.customers["bluefin"], 10).json()
    api.post(f"/api/v1/deals/{blocked['id']}/override-request")
    body = api.get("/api/v1/deals").json()
    assert [i["id"] for i in body["items"]][0] == blocked["id"]
    assert [i["id"] for i in body["pending"]] == [blocked["id"]]
    assert body["items"][0]["customer"] == "Bluefin Health"


def test_reprice_validation_and_unknown_customer(api, tenant):
    api.login("sales@aurva.example")
    ec = tenant.customers["bluefin"]
    assert api.post("/api/v1/deals", json={"end_customer_id": ec.id, "kind": "reprice", "plan_key": "standard"}).status_code == 422
    assert api.post("/api/v1/deals", json={"end_customer_id": ec.id, "kind": "reprice", "plan_key": "nope"}).status_code == 422
    assert api.post("/api/v1/deals", json={"end_customer_id": "missing", "kind": "discount", "percent_off": 5, "duration": "once"}).status_code == 404


def _audits(db, deal_id, action):
    from app.models import AuditEvent
    import json
    db.expire_all()
    return [json.loads(e.details_json) for e in db.query(AuditEvent).filter_by(subject_id=deal_id, action=action)]


def test_coupon_id_recorded_when_apply_fails(api, tenant, db, fake_stripe):
    seed(db, tenant); api.login("sales@aurva.example")
    fake_stripe.fail_next["apply_coupon"] = RuntimeError("apply boom")
    assert discount(api, tenant.customers["lantern"], 30).status_code == 502
    db.expire_all()
    deal = db.query(DealRequest).one()
    assert deal.status == "failed" and deal.stripe_object_id == "coupon_1"
    assert deal.decision_json["last_error"] == "apply boom"
    failed = _audits(db, deal.id, "deal.failed")
    assert failed[0]["stripe_object_id"] == "coupon_1" and failed[0]["error"] == "apply boom"


def test_failed_discount_can_be_retried_with_same_idempotency_key(api, tenant, db, fake_stripe):
    seed(db, tenant); api.login("sales@aurva.example")
    fake_stripe.fail_next["apply_coupon"] = RuntimeError("boom")
    discount(api, tenant.customers["lantern"], 30)
    db.expire_all()
    deal = db.query(DealRequest).one()
    r = api.post(f"/api/v1/deals/{deal.id}/retry")
    assert r.status_code == 200 and r.json()["status"] == "applied" and r.json()["last_error"] is None
    keys = [k["idempotency_key"] for n, k in fake_stripe.calls if n == "create_coupon"]
    assert keys == [deal.id, deal.id]
    assert _audits(db, deal.id, "deal.retried")


def test_failed_override_keeps_approver_and_is_retryable(api, tenant, db, fake_stripe):
    deal = _blocked_override_pending(api, tenant, db)
    api.login("finance2@aurva.example")
    fake_stripe.fail_next["create_coupon"] = RuntimeError("boom")
    assert api.post(f"/api/v1/deals/{deal['id']}/approve", json={"reason": "Strategic renewal"}).status_code == 502
    db.expire_all()
    row = db.get(DealRequest, deal["id"])
    assert row.status == "failed" and row.approver == "finance2@aurva.example" and row.override_reason == "Strategic renewal"
    assert _audits(db, deal["id"], "deal.failed")[0]["approver"] == "finance2@aurva.example"
    api.login("sales@aurva.example")
    assert api.post(f"/api/v1/deals/{deal['id']}/retry").status_code == 403
    api.login("finance2@aurva.example")
    r = api.post(f"/api/v1/deals/{deal['id']}/retry")
    assert r.status_code == 200 and r.json()["status"] == "overridden"
    assert [k["duration"] for n, k in fake_stripe.calls if n == "create_coupon"][-1] == "once"


def test_retry_rejected_unless_failed_or_applying(api, tenant, db):
    seed(db, tenant); api.login("sales@aurva.example")
    ok = discount(api, tenant.customers["lantern"], 30).json()
    assert api.post(f"/api/v1/deals/{ok['id']}/retry").status_code == 409


def test_deal_row_committed_before_stripe_call(api, tenant, db, db_engine, fake_stripe):
    from sqlalchemy.orm import sessionmaker
    seen = {}
    orig = fake_stripe.create_coupon

    def spy(**kw):
        with sessionmaker(bind=db_engine)() as other:
            row = other.get(DealRequest, kw["idempotency_key"])
            seen["status"] = row.status if row else None
        return orig(**kw)

    fake_stripe.create_coupon = spy
    seed(db, tenant); api.login("sales@aurva.example")
    assert discount(api, tenant.customers["lantern"], 30).json()["status"] == "applied"
    assert seen["status"] == "applying"


def test_margin_detail_deal_timestamps_are_unix_ints(api, tenant, db, fake_stripe):
    seed(db, tenant); fake_stripe.now = ts("2026-12-10"); api.login("finance@aurva.example")
    ec = tenant.customers["bluefin"]
    api.post("/api/v1/deals", json={"end_customer_id": ec.id, "kind": "reprice", "plan_key": "premium"})
    entry = api.get(f"/api/v1/margin/customers/{ec.id}").json()["deals"][0]
    assert entry["effective_at"] == ts("2027-01-10") and entry["notice_due_at"] == ts("2026-12-27")
    assert isinstance(entry["created_at"], str)


def _blocked_via_api_key_then_override_requested_by_finance(api, tenant, db):
    """R3 loophole: an API-key (or MCP) request is `requested_by` api:<key>, not the person behind it."""
    seed(db, tenant)
    db.add(DashboardUser(customer_id=tenant.tenant_id, email="finance2@aurva.example", role="finance_admin",
                         password_hash=hash_password(TEST_PASSWORD)))
    db.commit()
    deal = api.post("/api/v1/deals", headers={"X-API-Key": tenant.api_key}, json={
        "end_customer_id": tenant.customers["bluefin"].id, "kind": "discount", "percent_off": 10,
        "duration": "once"}).json()
    assert deal["status"] == "blocked" and deal["requested_by"] == "api:Test key"
    api.login("finance@aurva.example")
    assert api.post(f"/api/v1/deals/{deal['id']}/override-request").json()["status"] == "override_pending"
    return deal


def test_the_override_requester_cannot_approve_it(api, tenant, db, fake_stripe):
    deal = _blocked_via_api_key_then_override_requested_by_finance(api, tenant, db)
    r = api.post(f"/api/v1/deals/{deal['id']}/approve", json={"reason": "Strategic renewal"})
    assert r.status_code == 403 and r.json()["error"]["message"] == "Another finance admin must approve this."
    db.expire_all()
    assert db.get(DealRequest, deal["id"]).status == "override_pending"
    assert not [n for n, _ in fake_stripe.calls if n in ("create_coupon", "apply_coupon")]


def test_another_finance_admin_approves_an_override_requested_by_a_colleague(api, tenant, db, fake_stripe):
    deal = _blocked_via_api_key_then_override_requested_by_finance(api, tenant, db)
    api.login("finance2@aurva.example")
    r = api.post(f"/api/v1/deals/{deal['id']}/approve", json={"reason": "Strategic renewal"})
    assert r.status_code == 200 and r.json()["status"] == "overridden"
    assert r.json()["approver"] == "finance2@aurva.example"
    assert any(n == "apply_coupon" for n, _ in fake_stripe.calls)


def test_override_request_records_who_asked(api, tenant, db):
    deal = _blocked_via_api_key_then_override_requested_by_finance(api, tenant, db)
    db.expire_all()
    assert db.get(DealRequest, deal["id"]).decision_json["override_requested_by"] == "finance@aurva.example"
    assert _audits(db, deal["id"], "deal.override_requested")[0]["status"] == "override_pending"


def test_applied_reprice_audit_records_the_r2_dates(api, tenant, db, fake_stripe):
    seed(db, tenant); fake_stripe.now = ts("2026-12-10"); api.login("finance@aurva.example")
    body = api.post("/api/v1/deals", json={"end_customer_id": tenant.customers["bluefin"].id, "kind": "reprice",
                                           "plan_key": "premium"}).json()
    applied = _audits(db, body["id"], "deal.applied")[0]
    assert applied["effective_at"] == ts("2027-01-10") and applied["notice_due_at"] == ts("2026-12-27")


def test_applied_discount_audit_has_no_r2_dates(api, tenant, db):
    seed(db, tenant); api.login("sales@aurva.example")
    applied = _audits(db, discount(api, tenant.customers["lantern"], 30).json()["id"], "deal.applied")[0]
    assert "effective_at" not in applied and "notice_due_at" not in applied


def test_evaluate_is_unit_aware_for_tokens(api, db, growth):
    from datetime import datetime, timezone
    from app.models import Call
    ec = growth.customer
    db.add(Call(tenant_id=ec.tenant_id, end_customer_id=ec.id, call_id="u1",
                started_at=datetime(2026, 12, 11, tzinfo=timezone.utc), duration_seconds=0,
                billable_minutes=1_000_000, unit="tokens", raw_quantity=1_000_000, costs_json={"llm": 1_500_000},
                cost_total_micros=1_500_000, payload_hash="0" * 64, prev_hash="0" * 64, row_hash="0" * 64))
    db.commit()
    api.login("finance@acme.example")
    body = api.post("/api/v1/deals/evaluate", json={"end_customer_id": ec.id, "kind": "discount",
                                                    "percent_off": 90}).json()
    assert body["allowed"] is False
    assert body["explanation"] == (
        "Acme Client One's usage costs $0.0015/1K tokens over the last 30 days. "
        "At your 25% floor the lowest price you can charge is $0.002/1K tokens. "
        "This discount would charge $0.0012/1K tokens.")
