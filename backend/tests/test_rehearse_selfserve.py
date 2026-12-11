import json

import httpx
import pytest

from scripts import rehearse, rehearse_selfserve as rs

KEY = "sk_test_rehearsal"
PASSWORD = "demo-password-from-env"
FOOTER = "Verified against the usage ledger by MarginPulse · ledger #abcd1234 · 3 events"


class FakeSdk:
    def __init__(self, api_key, base_url=None):
        self.calls = []

    def record_usage(self, events):
        self.calls.append(events)
        return [{"event_id": e["event_id"], "status": "accepted"} for e in events]


def make_client(*, features=None, invoice_status="sent", log=None, quotes_pdf=b"%PDF-1.7" + b"x" * 2000,
                taken=(), bodies=None, margin_bps=3017):
    features = {"usage_alerts": True, "quotes": True, "cancel_at_source": True} if features is None else features
    seen = log if log is not None else []
    sent = bodies if bodies is not None else []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.method, req.url.path))
        p, m = req.url.path, req.method
        if req.content:
            sent.append((p, json.loads(req.content)))
        if p == "/api/v1/auth/register":
            if json.loads(req.content)["email"] in taken:
                return httpx.Response(409, json={"error": {"message": "An account with this email already exists"}})
            return httpx.Response(200, json={"user": {}})
        if p == "/api/v1/auth/me":
            return httpx.Response(200, json={"tenant": {"id": "t1", "features": features}})
        if p == "/api/v1/team":
            return httpx.Response(201, json={"temporary_password": "tmp-password"})
        if p == "/api/v1/auth/login":
            return httpx.Response(200, json={})
        if p == "/api/v1/stripe/connection":
            return httpx.Response(200, json={"account_name": "Sandbox"})
        if p == "/api/v1/plans":
            body = req.read().decode()
            return httpx.Response(201, json={"plan_key": "growth" if "Growth" in body else "card"})
        if p == "/api/v1/setup/checkout-link":
            return httpx.Response(200, json={"url": "https://checkout.stripe.com/c/pay/cs_test_1"})
        if p == "/api/v1/customers":
            return httpx.Response(201, json={"id": "ec1", "collection": "send_invoice"})
        if p.endswith("/alert"):
            return httpx.Response(200, json={})
        if p == "/api/v1/auth/api-keys":
            return httpx.Response(200, json={"api_key": "mp_live_abc"})
        if p == "/api/v1/margin/customers":
            return httpx.Response(200, json={
                "unit": {"per": 1000}, "alerts": [{"end_customer_id": "ec1"}] if features.get("usage_alerts") else [],
                "customers": [{"end_customer_id": "ec1", "margin_bps": margin_bps, "status": "healthy",
                               "price_micros_per_min": 1990, "cost_micros_per_min": 1389,
                               "cost_mix_micros_per_min": {"llm": 1191, "embedding": 198}}]})
        if p == "/api/v1/setup/mode":
            return httpx.Response(200, json={"mode": "enforce"})
        if p == "/api/v1/deals":
            pct = __import__("json").loads(req.read())["percent_off"]
            if pct == rs.BLOCKED_PERCENT:
                return httpx.Response(200, json={"id": "d1", "status": "blocked", "stripe_object_id": None})
            return httpx.Response(200, json={"id": "d2", "status": "applied", "stripe_object_id": "co_1"})
        if p == "/api/v1/deals/d1/override-request":
            return httpx.Response(200, json={"id": "d1", "status": "override_pending"})
        if p == "/api/v1/deals/d2/quote":
            return httpx.Response(200, json={"id": "d2", "stripe_quote_id": "qt_1"})
        if p == "/api/v1/deals/d2/quote/pdf":
            return httpx.Response(200, content=quotes_pdf)
        if p == "/api/v1/demo/advance-clock":
            return httpx.Response(200, json={"advanced_to": 1})
        if p == "/api/v1/invoices":
            return httpx.Response(200, json={"items": [{
                "end_customer_id": "ec1", "stripe_invoice_id": "in_1", "status": invoice_status,
                "ledger_quantity": 1_030_000, "collection_method": "send_invoice", "footer_text": FOOTER,
                "invoice_total_cents": 1180, "diff_json": None}]})
        if p == "/api/v1/audit/verify":
            return httpx.Response(200, json={"calls": {"ok": True}, "audit": {"ok": True}})
        return httpx.Response(404, json={"error": {"message": f"unexpected {m} {p}"}})
    return httpx.Client(base_url="http://t", transport=httpx.MockTransport(handler)), seen


def instant_clock():
    t = [0.0]
    return rehearse.Clock(sleep=lambda s: t.__setitem__(0, t[0] + s), now=lambda: t[0])


def reader(_id):
    return {"status": "open", "collection_method": "send_invoice", "footer": FOOTER, "custom_fields": []}


def go(client, **kw):
    return rs.run(client, stripe_key=KEY, password=PASSWORD, clock=instant_clock(), sdk_factory=FakeSdk,
                  invoice_reader=reader, teammate_client=kw.pop("mate", None) or make_client()[0], **kw)


def _bodies(bodies, path):
    return [b for p, b in bodies if p == path]


def test_happy_path_prints_ok(capsys, monkeypatch):
    client, _ = make_client()
    monkeypatch.setattr(rs, "BASE_URL", "http://t")
    go(client)
    out = capsys.readouterr().out
    assert "time to first margin" in out and "quote qt_1" in out and "footer read back" in out


def test_key_and_password_are_never_printed(capsys):
    client, _ = make_client()
    go(client)
    cap = capsys.readouterr()
    assert KEY not in cap.out + cap.err and PASSWORD not in cap.out + cap.err
    assert "password: same as DEMO_PASSWORD" in cap.out


def test_registers_acme_ai_with_the_known_login(capsys):
    bodies = []
    client, _ = make_client(bodies=bodies)
    go(client)
    [reg] = _bodies(bodies, "/api/v1/auth/register")
    assert reg == {"company_name": "Acme AI", "email": "finance@acme-ai.example", "password": PASSWORD}
    out = capsys.readouterr().out
    assert "sign in as finance@acme-ai.example" in out and "prepared company Acme AI" in out


def test_taken_email_gets_a_unique_suffix_and_is_printed(capsys, monkeypatch):
    monkeypatch.setattr(rs.time, "time", lambda: 1_765_000_000)
    bodies = []
    client, _ = make_client(bodies=bodies, taken={"finance@acme-ai.example"})
    go(client)
    regs = _bodies(bodies, "/api/v1/auth/register")
    assert [r["email"] for r in regs] == ["finance@acme-ai.example", "finance+1765000000@acme-ai.example"]
    out = capsys.readouterr().out
    assert "finance@acme-ai.example is already registered" in out
    assert "sign in as finance+1765000000@acme-ai.example" in out


def test_demo_email_comes_from_the_environment():
    assert rs.demo_email({}) == "finance@acme-ai.example"
    assert rs.demo_email({"SELF_SERVE_DEMO_EMAIL": " cfo@acme.example "}) == "cfo@acme.example"


def test_growth_is_a_no_fee_token_plan_and_costs_are_about_70_percent_of_price():
    from app.money import Tier, graduated_charge_cents, parse_usd_to_micros
    bodies = []
    client, _ = make_client(bodies=bodies)
    go(client)
    growth = next(b for b in _bodies(bodies, "/api/v1/plans") if b["name"] == "Growth")
    assert growth["platform_fee_cents"] == 0 and growth["collection"]["method"] == "send_invoice"
    assert growth["tiers"] == [{"up_to_display": 1_000_000, "unit_amount_micros": 2000},
                               {"up_to_display": None, "unit_amount_micros": 1500}]
    assert {k for _, _, c in rs.USAGE for k in c} == {"llm", "embedding"}
    price = graduated_charge_cents(rs.TOTAL_TOKENS, (Tier(1_000_000, 2000), Tier(None, 1500)), 1000) * 10_000
    cost = sum(parse_usd_to_micros(v) for _, _, c in rs.USAGE for v in c.values())
    assert 0.69 <= cost / price <= 0.71


def test_margin_far_from_30_percent_fails():
    client, _ = make_client(margin_bps=4500)
    with pytest.raises(rehearse.RehearsalError, match="not ~30%"):
        go(client)


def test_discounts_are_10_blocked_and_2_applied_then_quoted():
    bodies, seen = [], []
    client, _ = make_client(bodies=bodies, log=seen)
    go(client)
    assert [b["percent_off"] for b in _bodies(bodies, "/api/v1/deals")] == [10, 2]
    assert ("POST", "/api/v1/deals/d2/quote") in seen and ("GET", "/api/v1/deals/d2/quote/pdf") in seen


def test_live_key_refused_before_any_request(monkeypatch, capsys):
    monkeypatch.setenv("SELF_SERVE_STRIPE_KEY", "sk_live_x")
    _, seen = make_client()
    assert rs.main() == 1
    assert seen == []


def test_key_falls_back_to_stripe_secret_key():
    assert rs.pick_key({"STRIPE_SECRET_KEY": " sk_test_a "}) == "sk_test_a"
    assert rs.pick_key({"SELF_SERVE_STRIPE_KEY": "sk_test_b", "STRIPE_SECRET_KEY": "sk_test_a"}) == "sk_test_b"
    assert rs.pick_key({}) == ""


def test_flag_off_extras_are_skipped(capsys):
    client, _ = make_client(features={"usage_alerts": False, "quotes": False, "cancel_at_source": False})
    go(client)
    out = capsys.readouterr().out
    assert out.count("skipped (feature off)") == 2 and "audit chains verify" in out


def test_timeout_reports_last_state():
    client, _ = make_client(invoice_status="waiting")
    with pytest.raises(rehearse.RehearsalError, match="timeout waiting for invoice"):
        go(client)


def test_short_pdf_fails():
    client, _ = make_client(quotes_pdf=b"%PDF-tiny")
    with pytest.raises(rehearse.RehearsalError, match="quote PDF invalid"):
        go(client)


def test_footer_missing_on_stripe_fails():
    client, _ = make_client()
    with pytest.raises(rehearse.RehearsalError, match="footer missing"):
        rs.run(client, stripe_key=KEY, password=PASSWORD, clock=instant_clock(), sdk_factory=FakeSdk,
               teammate_client=make_client()[0],
               invoice_reader=lambda _i: {"status": "open", "collection_method": "send_invoice", "footer": None,
                                          "custom_fields": []})
