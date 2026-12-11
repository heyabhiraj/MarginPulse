import json

import httpx
import pytest

from scripts import rehearse

P0, P1 = 1_796_913_540, 1_799_591_940  # minute-aligned period, as on the live invoices
STANDARD = [{"up_to": 10_000, "unit_amount_micros": 120_000}, {"up_to": 50_000, "unit_amount_micros": 100_000},
            {"up_to": None, "unit_amount_micros": 90_000}]
PREMIUM = [{"up_to": 10_000, "unit_amount_micros": 180_000}, {"up_to": 50_000, "unit_amount_micros": 160_000},
           {"up_to": None, "unit_amount_micros": 140_000}]
LEDGER = {"cc_bluefin": 40_120, "cc_lantern": 60_050, "cc_northwind": 18_010}
USAGE_CENTS = {"cc_bluefin": 421_400, "cc_lantern": 610_450, "cc_northwind": 200_100}  # Stripe's usage lines


class FakeClock(rehearse.Clock):
    def __init__(self):
        self.t = 0.0
        super().__init__(sleep=self._sleep, now=lambda: self.t)

    def _sleep(self, s):
        self.t += s


def _deal(body, status, stripe_object_id=None, effective_at=None):
    return {"id": f"deal_{body['kind']}_{body['end_customer_id']}", "status": status,
            "stripe_object_id": stripe_object_id, "effective_at": effective_at,
            "notice_due_at": effective_at - 14 * 86_400 if effective_at else None,
            "decision": {"explanation": "math"}}


def default_deal(body):
    ref = body["end_customer_id"].removeprefix("id_")
    if body["kind"] == "discount" and ref == "cc_bluefin":
        return _deal(body, "blocked")
    if body["kind"] == "discount" and ref == "cc_lantern":
        return _deal(body, "applied", "coupon_1")
    if body["kind"] == "reprice" and ref == "cc_bluefin":
        return _deal(body, "applied", "sub_sched_1", effective_at=P1)
    raise AssertionError(f"unexpected deal {body}")


def invoice_item(ref, status, **fields):
    """Shape of GET /api/v1/invoices items; defaults follow the demo (Bluefin +20 min, Lantern 30% off)."""
    ledger = LEDGER[ref]
    stripe_qty = ledger + 20 if ref == "cc_bluefin" else ledger
    usage = USAGE_CENTS[ref]
    total = usage + 50_000
    if ref == "cc_lantern":
        total = total * 70 // 100
    item = {"end_customer_id": f"id_{ref}", "stripe_invoice_id": f"in_{ref}", "status": status,
            "stripe_quantity": stripe_qty, "ledger_quantity": ledger, "stripe_amount_cents": usage,
            "correction_cents": 0, "invoice_total_cents": total, "diff_json": None}
    if ref == "cc_bluefin" and status == "held":
        item["diff_json"] = {"stripe_quantity": stripe_qty, "ledger_quantity": ledger,
                             "delta_minutes": 20, "delta_cents": 200}
    item.update(fields.get(ref, {}))
    return item


def make_client(invoice_script, calls, sync_ok=True, audit_ok=True, deal=default_deal, invoice_fields=None,
                bodies=None):
    state = {"invoices": 0, "progress": 0, "sync": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(f"{req.method} {req.url.path}")
        p = req.url.path
        if p == "/api/v1/auth/login":
            return httpx.Response(200, json={"user": {}})
        if p == "/api/v1/demo/simulate":
            return httpx.Response(200, json={"running": True})
        if p == "/api/v1/demo/progress":
            state["progress"] += 1
            return httpx.Response(200, json={"running": state["progress"] < 2, "calls_done": 9,
                                             "calls_total": 9, "error": None})
        if p == "/api/v1/demo/stripe-sync":
            state["sync"] += 1
            ok = sync_ok and state["sync"] > 1
            return httpx.Response(200, json={"customers": [
                {"external_ref": r, "ok": ok, "ledger_minutes": m, "stripe_minutes": m} for r, m in LEDGER.items()]})
        if p == "/api/v1/margin/customers":
            return httpx.Response(200, json={
                "customers": [{"external_ref": r, "end_customer_id": f"id_{r}", "plan_key": "standard"}
                              for r in ("cc_bluefin", "cc_lantern", "cc_northwind")],
                "period": {"start": P0, "end": P1}})
        if p == "/api/v1/plans":
            return httpx.Response(200, json={"plans": [
                {"plan_key": "standard", "platform_fee_cents": 50_000, "tiers": STANDARD},
                {"plan_key": "premium", "platform_fee_cents": 50_000, "tiers": PREMIUM}]})
        if p == "/api/v1/deals" and req.method == "POST":
            body = json.loads(req.content)
            if bodies is not None:
                bodies.append(body)
            return httpx.Response(200, json=deal(body))
        if p == "/api/v1/demo/inject-duplicate":
            assert json.loads(req.content) == {"end_customer_id": "id_cc_bluefin", "minutes": 20}
            return httpx.Response(200, json={})
        if p == "/api/v1/demo/advance-clock":
            return httpx.Response(200, json={})
        if p == "/api/v1/invoices":
            i = min(state["invoices"], len(invoice_script) - 1)
            state["invoices"] += 1
            return httpx.Response(200, json={"items": [
                invoice_item(r, s, **(invoice_fields or {})) for r, s in invoice_script[i].items()]})
        if p == "/api/v1/invoices/in_cc_bluefin/correct":
            return httpx.Response(200, json={})
        if p == "/api/v1/audit/verify":
            return httpx.Response(200, json={"calls": {"ok": True}, "audit": {"ok": audit_ok}})
        return httpx.Response(404)
    return httpx.Client(base_url="http://t", transport=httpx.MockTransport(handler))


HELD = {"cc_bluefin": "held", "cc_lantern": "paid", "cc_northwind": "paid"}
PAID = {"cc_bluefin": "paid", "cc_lantern": "paid", "cc_northwind": "paid"}
WAIT = {"cc_bluefin": "waiting", "cc_lantern": "waiting", "cc_northwind": "waiting"}
POLLS = ("GET /api/v1/demo/progress", "GET /api/v1/demo/stripe-sync", "GET /api/v1/invoices",
         "GET /api/v1/margin/customers", "GET /api/v1/plans")


def run(client):
    return rehearse.run(client, email="a@b.c", password="x" * 12, clock=FakeClock())


def test_full_flow(capsys):
    calls, bodies = [], []
    client = make_client([WAIT, HELD, PAID], calls, bodies=bodies)
    elapsed = run(client)
    assert elapsed >= 60
    order = [c for c in calls if c not in POLLS]
    assert order == ["POST /api/v1/auth/login", "POST /api/v1/demo/simulate",
                     "POST /api/v1/deals", "POST /api/v1/deals", "POST /api/v1/deals",
                     "POST /api/v1/demo/inject-duplicate", "POST /api/v1/demo/advance-clock",
                     "POST /api/v1/invoices/in_cc_bluefin/correct", "GET /api/v1/audit/verify"]
    assert calls.index("GET /api/v1/margin/customers") > calls.index("GET /api/v1/demo/stripe-sync")
    assert calls.index("POST /api/v1/deals") > max(i for i, c in enumerate(calls) if c == "GET /api/v1/demo/stripe-sync")
    assert bodies == [
        {"end_customer_id": "id_cc_bluefin", "kind": "discount", "percent_off": 10, "duration": "once"},
        {"end_customer_id": "id_cc_lantern", "kind": "discount", "percent_off": 30, "duration": "forever"},
        {"end_customer_id": "id_cc_bluefin", "kind": "reprice", "plan_key": "premium"},
    ]
    out = capsys.readouterr().out
    assert "Bluefin 10% discount blocked" in out and "nothing sent to Stripe" in out
    assert "Lantern 30% forever discount applied" in out
    assert "Bluefin moved to premium" in out and "2027-01-10" in out
    # The held diff is computed from the ledger and the standard tiers (+20 min at 10¢), then printed.
    assert "Stripe 40,140 min vs ledger 40,120: +20 min, +200 cents = $2.00" in out
    assert "Lantern paid with 30% off" in out


def test_main_prints_ok(monkeypatch, capsys):
    client = make_client([HELD, PAID], [])
    monkeypatch.setattr(rehearse.httpx, "Client", lambda **kw: client)
    real_run = rehearse.run
    monkeypatch.setattr(rehearse, "run", lambda c, **kw: real_run(c, clock=FakeClock(), **kw))
    assert rehearse.main() == 0
    assert "REHEARSAL OK in" in capsys.readouterr().out


def test_timeout_exits_1(monkeypatch, capsys):
    client = make_client([WAIT], [])
    monkeypatch.setattr(rehearse.httpx, "Client", lambda **kw: client)
    real_run = rehearse.run
    monkeypatch.setattr(rehearse, "run", lambda c, **kw: real_run(c, clock=FakeClock(), **kw))
    assert rehearse.main() == 1
    err = capsys.readouterr().err
    assert "timeout" in err and "cc_bluefin=waiting" in err


def test_audit_broken_fails():
    client = make_client([HELD, PAID], [], audit_ok=False)
    with pytest.raises(rehearse.RehearsalError):
        run(client)


def _with(**changes):
    def deal(body):
        out = default_deal(body)
        key = (body["kind"], body["end_customer_id"].removeprefix("id_"))
        out.update(changes.get(f"{key[0]}_{key[1]}", {}))
        return out
    return deal


def test_bluefin_discount_must_be_blocked_before_anything_reaches_stripe():
    calls = []
    client = make_client([HELD, PAID], calls, deal=_with(discount_cc_bluefin={"status": "applied",
                                                                              "stripe_object_id": "coupon_9"}))
    with pytest.raises(rehearse.RehearsalError, match="Bluefin 10% discount"):
        run(client)
    assert "POST /api/v1/demo/inject-duplicate" not in calls


def test_lantern_discount_must_be_applied():
    client = make_client([HELD, PAID], [], deal=_with(discount_cc_lantern={"status": "blocked",
                                                                          "stripe_object_id": None}))
    with pytest.raises(rehearse.RehearsalError, match="Lantern 30% discount"):
        run(client)


def test_reprice_must_take_effect_at_the_boundary_the_advance_crosses():
    client = make_client([HELD, PAID], [], deal=_with(reprice_cc_bluefin={"effective_at": P1 + 31 * 86_400}))
    with pytest.raises(rehearse.RehearsalError, match="period end"):
        run(client)


def test_bluefin_diff_must_match_the_ledger_math():
    wrong = {"cc_bluefin": {"diff_json": {"stripe_quantity": 40_140, "ledger_quantity": 40_120,
                                          "delta_minutes": 20, "delta_cents": 300}}}
    client = make_client([HELD, PAID], [], invoice_fields=wrong)
    with pytest.raises(rehearse.RehearsalError, match="delta_cents"):
        run(client)


def test_lantern_must_be_paid_with_its_discount():
    full_price = {"cc_lantern": {"invoice_total_cents": 610_450 + 50_000}}
    client = make_client([HELD, PAID], [], invoice_fields=full_price)
    with pytest.raises(rehearse.RehearsalError, match="Lantern"):
        run(client)


def test_timeout_shows_why_a_row_is_held(monkeypatch, capsys):
    stuck = {"cc_bluefin": "held", "cc_lantern": "held", "cc_northwind": "paid"}
    why = {"cc_lantern": {"diff_json": {"reason": "more than one usage price or period on invoice"}}}
    client = make_client([stuck], [], invoice_fields=why)
    monkeypatch.setattr(rehearse.httpx, "Client", lambda **kw: client)
    real_run = rehearse.run
    monkeypatch.setattr(rehearse, "run", lambda c, **kw: real_run(c, clock=FakeClock(), **kw))
    assert rehearse.main() == 1
    assert "cc_lantern=held {'reason': 'more than one usage price or period on invoice'}" in capsys.readouterr().err
