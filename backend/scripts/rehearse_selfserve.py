"""Live rehearsal of the self-serve journey (spec §1 criterion 2) against a running dev API and a Stripe sandbox.

Registers "Acme AI" with a known login (SELF_SERVE_DEMO_EMAIL, default finance@acme-ai.example, and the DEMO_PASSWORD
password; a unique +suffix when that email is already taken), connects the Stripe test key, builds a NO-FEE token plan
(net-30 "Growth": first 1,000,000 tokens at $0.002/1K, then $0.0015/1K) and a card plan "Card", creates a Checkout link
(checked as a link only), adds a net-30 customer on a test clock, records usage through the Python SDK with costs of
about 70% of the price (llm + embedding, so the margin is about 30%), sets and triggers a usage alert, checks that a 10%
discount is blocked by the 25% floor and a 2% one is applied, quotes it (a usage-only quote) and fetches the PDF,
advances the test clock past the period end and waits for the net-30 invoice to be verified (held invoices are
corrected) and SENT with the verified footer, which is read back from Stripe itself. The hash chains must verify.
The prepared company is left for the showcase: sign in with its email to show the footer, Sent/due and the portal.

The key is SELF_SERVE_STRIPE_KEY if set, else STRIPE_SECRET_KEY (one shared sandbox). It is read from the environment,
sent only in the connection PUT body and never printed; neither is the password. Live keys are refused before any
request.

Run: make rehearse-selfserve     (MP_URL overrides http://localhost:8000)
Prints one line per step, `SELF-SERVE REHEARSAL OK in Ns` on success; exits 1 with the last observed state on failure.
"""
import os
import sys
import time
from pathlib import Path
from typing import Callable

import httpx

from scripts.rehearse import Clock, RehearsalError, poll

BASE_URL = os.environ.get("MP_URL", "http://localhost:8000")
COMPANY = "Acme AI"
DEFAULT_EMAIL = "finance@acme-ai.example"
FOOTER_PREFIX = "Verified against the usage ledger by MarginPulse"
CHECKOUT_PREFIX = "https://checkout.stripe.com/"
ALERT_THRESHOLD = 1_000_000
# (event id suffix, tokens, {component: USD}): 1,030,000 tokens priced $2.045 (no fee) costing $1.4315, 70% of the
# price, so the margin is ~30%: a 10% discount falls under the 25% floor (blocked), a 2% one stays above it.
USAGE = [("a", 500_000, {"llm": "0.60", "embedding": "0.10"}),
         ("b", 500_000, {"llm": "0.60", "embedding": "0.10"}),
         ("c", 30_000, {"llm": "0.027", "embedding": "0.0045"})]
TOTAL_TOKENS = sum(u[1] for u in USAGE)
BLOCKED_PERCENT, ALLOWED_PERCENT = 10, 2
MARGIN_BPS_RANGE = (2600, 3400)  # ~30%: far enough from the floor for 2% to pass and 10% to fail
GROWTH = {"name": "Growth", "platform_fee_cents": 0, "unit": "tokens",
          "collection": {"method": "send_invoice", "days_until_due": 30},
          "tiers": [{"up_to_display": 1_000_000, "unit_amount_micros": 2000},
                    {"up_to_display": None, "unit_amount_micros": 1500}]}
CARD = {"name": "Card", "platform_fee_cents": 500, "unit": "tokens",
        "tiers": [{"up_to_display": None, "unit_amount_micros": 2000}]}


def say(msg: str) -> None:
    print(f"[rehearse-selfserve] {msg}", flush=True)


def _ok(resp: httpx.Response, what: str) -> dict:
    if resp.status_code >= 400:
        try:
            message = resp.json().get("error", {}).get("message", "")
        except Exception:  # noqa: BLE001
            message = ""
        raise RehearsalError(f"{what} failed: HTTP {resp.status_code} {message}".strip())
    return resp.json()


def stripe_invoice_reader(stripe_key: str) -> Callable[[str], dict]:
    """Reads one invoice straight from Stripe (the footer lives there), with the rehearsal key."""
    def read(invoice_id: str) -> dict:
        import stripe
        inv = stripe.Invoice.retrieve(invoice_id, api_key=stripe_key)
        return {"status": inv.get("status"), "collection_method": inv.get("collection_method"),
                "footer": inv.get("footer"),
                "custom_fields": [{"name": f.get("name"), "value": f.get("value")} for f in inv.get("custom_fields") or []]}
    return read


def _tail(invoices: list[dict]) -> str:
    return ", ".join(f"{i['status']}(ledger={i.get('ledger_quantity')})" for i in invoices) or "no invoices"


def register(client: httpx.Client, *, email: str, password: str, stamp: int) -> str:
    """Registers COMPANY with `email`; when an earlier run already took it, with `local+<stamp>@domain` instead.
    Returns the email that signs in. The password is never printed."""
    body = {"company_name": COMPANY, "email": email, "password": password}
    resp = client.post("/api/v1/auth/register", json=body)
    if resp.status_code == 409:
        local, _, domain = email.partition("@")
        taken, email = email, f"{local}+{stamp}@{domain}"
        say(f"{taken} is already registered (an earlier run); using {email}")
        resp = client.post("/api/v1/auth/register", json={**body, "email": email})
    _ok(resp, "register")
    return email


def run(client: httpx.Client, *, stripe_key: str, password: str, email: str = DEFAULT_EMAIL,
        clock: Clock | None = None, sdk_factory=None, invoice_reader: Callable[[str], dict] | None = None,
        teammate_client: httpx.Client | None = None) -> float:
    if sdk_factory is None:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk" / "python"))
        from marginpulse import MarginPulse as sdk_factory  # noqa: N813
    clock = clock or Clock()
    invoice_reader = invoice_reader or stripe_invoice_reader(stripe_key)
    start = clock.now()
    stamp = int(time.time())
    domain = email.partition("@")[2] or "acme-ai.example"
    mate_email = f"teammate{stamp}@{domain}"

    email = register(client, email=email, password=password, stamp=stamp)
    me = _ok(client.get("/api/v1/auth/me"), "me")
    features = me["tenant"].get("features", {})
    say(f"registered {COMPANY} (tenant {me['tenant']['id']}); sign in as {email}, password: same as DEMO_PASSWORD")

    team = _ok(client.post("/api/v1/team", json={"email": mate_email, "role": "finance_admin"}), "add teammate")
    mate = teammate_client if teammate_client is not None else httpx.Client(base_url=str(client.base_url), timeout=30)
    _ok(mate.post("/api/v1/auth/login", json={"email": mate_email, "password": team["temporary_password"]}),
        "teammate login")
    say("added a finance-admin teammate and signed them in")

    conn = _ok(client.put("/api/v1/stripe/connection", json={"api_key": stripe_key}), "connect Stripe")
    say(f"connected Stripe account {conn.get('account_name') or conn.get('account_id')}")

    growth = _ok(client.post("/api/v1/plans", json=GROWTH), "create Growth plan")
    card = _ok(client.post("/api/v1/plans", json=CARD), "create Card plan")
    say(f"created plans {growth['plan_key']} (net-30, no platform fee) and {card['plan_key']} (card); unit tokens, "
        "tiers per 1K")

    link = _ok(client.post("/api/v1/setup/checkout-link", json={
        "name": "Card Buyer", "country": "US", "external_ref": f"card-{stamp}", "plan_key": card["plan_key"]}),
        "checkout link")
    if not str(link.get("url", "")).startswith(CHECKOUT_PREFIX):
        raise RehearsalError("checkout link does not start with https://checkout.stripe.com/")
    say("Checkout link created for the Card plan (not paid)")

    ref = f"growth-{stamp}"
    customer = _ok(client.post("/api/v1/customers", json={
        "name": "Net30 Customer", "email": f"billing{stamp}@rehearsal.example", "country": "US",
        "external_ref": ref, "plan_key": growth["plan_key"], "test_clock": True,
        "address": {"line1": "510 Townsend St", "city": "San Francisco", "state": "CA", "postal_code": "94103"}}),
        "add customer")
    cid = customer["id"]
    say(f"added net-30 customer {cid} on a test clock ({customer.get('collection')})")

    alerts_on = features.get("usage_alerts", False)
    if alerts_on:
        _ok(client.put(f"/api/v1/customers/{cid}/alert", json={"threshold_units": ALERT_THRESHOLD}), "set alert")
        say(f"usage alert set at {ALERT_THRESHOLD:,} tokens")
    else:
        say("usage alert: skipped (feature off)")

    key = _ok(client.post("/api/v1/auth/api-keys", json={"name": "rehearsal"}), "create API key")["api_key"]
    sdk = sdk_factory(key, base_url=str(client.base_url).rstrip("/"))
    events = [{"event_id": f"rehearsal-{stamp}-{s}", "customer": ref,
               "occurred_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time())),
               "quantity": q, "costs": c} for s, q, c in USAGE]
    results = sdk.record_usage(events)
    bad = [r for r in results if r.get("status") != "accepted"]
    if bad:
        raise RehearsalError(f"usage events not accepted: {bad}")
    say(f"recorded {TOTAL_TOKENS:,} tokens in {len(events)} events through the SDK")

    t0 = clock.now()

    def margin_row():
        body = _ok(client.get("/api/v1/margin/customers"), "margin customers")
        return body, next((c for c in body["customers"] if c["end_customer_id"] == cid), None)
    body, row = poll(margin_row, lambda s: s[1] is not None and s[1].get("margin_bps") is not None,
                     what="customer margin", timeout=180, interval=3, clock=clock,
                     describe=lambda s: str(s[1]))
    ttfm = int(clock.now() - t0)
    say(f"time to first margin: {ttfm}s (target < 180s)")
    per = body["unit"]["per"]
    say(f"margin {row['margin_bps'] / 100:.1f}% ({row['status']}): price {row['price_micros_per_min']} / cost "
        f"{row['cost_micros_per_min']} micros per {per:,} tokens; cost mix {row['cost_mix_micros_per_min']}")
    low, high = MARGIN_BPS_RANGE
    if not low <= row["margin_bps"] <= high:
        raise RehearsalError(f"margin {row['margin_bps'] / 100:.1f}% is not ~30% ({low / 100:.0f}-{high / 100:.0f}%): "
                             "the 10% blocked / 2% applied check would not hold")

    if alerts_on:
        _, _row = poll(margin_row, lambda s: any(a["end_customer_id"] == cid for a in s[0]["alerts"]),
                       what="usage alert", timeout=300, interval=10, clock=clock,
                       describe=lambda s: f"alerts={s[0]['alerts']}")
        say(f"usage alert triggered {int(clock.now() - t0)}s after usage was recorded")

    _ok(client.put("/api/v1/setup/mode", json={"mode": "enforce"}), "enforce mode")
    blocked = _ok(client.post("/api/v1/deals", json={"end_customer_id": cid, "kind": "discount",
                                                     "percent_off": BLOCKED_PERCENT, "duration": "forever"}),
                  "blocked discount")
    if blocked["status"] != "blocked" or blocked.get("stripe_object_id"):
        raise RehearsalError(f"{BLOCKED_PERCENT}% discount: expected blocked with nothing sent to Stripe, got "
                             f"status={blocked['status']} decision={blocked.get('decision')}")
    say(f"{BLOCKED_PERCENT}% discount blocked by the margin floor (R1); nothing sent to Stripe")
    asked = _ok(client.post(f"/api/v1/deals/{blocked['id']}/override-request"), "override request")
    if asked["status"] != "override_pending":
        raise RehearsalError(f"override request: expected override_pending, got {asked['status']}")
    say("override requested; leaving it pending (approving would apply the discount to the live invoice)")

    applied = _ok(client.post("/api/v1/deals", json={"end_customer_id": cid, "kind": "discount",
                                                     "percent_off": ALLOWED_PERCENT, "duration": "forever"}),
                  "allowed discount")
    if applied["status"] != "applied" or not applied.get("stripe_object_id"):
        raise RehearsalError(f"{ALLOWED_PERCENT}% discount: expected applied with a coupon, got "
                             f"status={applied['status']} decision={applied.get('decision')}")
    say(f"{ALLOWED_PERCENT}% forever discount applied (coupon {applied['stripe_object_id']})")

    if features.get("quotes", False):
        quoted = _ok(client.post(f"/api/v1/deals/{applied['id']}/quote"), "create quote")
        if not quoted.get("stripe_quote_id"):
            raise RehearsalError("quote created without a Stripe quote id")
        pdf = client.get(f"/api/v1/deals/{applied['id']}/quote/pdf")
        if pdf.status_code != 200 or not pdf.content.startswith(b"%PDF") or len(pdf.content) < 1024:
            raise RehearsalError(f"quote PDF invalid: HTTP {pdf.status_code}, {len(pdf.content)} bytes")
        say(f"quote {quoted['stripe_quote_id']} created for the no-fee plan (usage price + coupon); PDF fetched "
            f"({len(pdf.content):,} bytes)")
    else:
        say("quote: skipped (feature off)")

    _ok(client.post("/api/v1/demo/advance-clock"), "advance-clock")
    say("test clock advanced past the period end")

    def usage_invoice():
        items = _ok(client.get("/api/v1/invoices"), "invoices")["items"]
        return [i for i in items if i["end_customer_id"] == cid and i.get("ledger_quantity")]
    done = ("sent", "held", "paid")
    invs = poll(usage_invoice, lambda xs: any(i["status"] in done for i in xs), what="invoice", timeout=600,
                interval=10, clock=clock, describe=_tail)
    inv = next(i for i in invs if i["status"] in done)
    if inv["status"] == "held":
        say(f"invoice {inv['stripe_invoice_id']} held (diff {inv.get('diff_json')}); applying the correction")
        _ok(client.post(f"/api/v1/invoices/{inv['stripe_invoice_id']}/correct"), "correct")
        invs = poll(usage_invoice, lambda xs: any(i["status"] in ("sent", "paid") for i in xs),
                    what="invoice after correction", timeout=600, interval=10, clock=clock, describe=_tail)
        inv = next(i for i in invs if i["status"] in ("sent", "paid"))
    if inv["status"] != "sent":
        raise RehearsalError(f"net-30 invoice should be sent, not {inv['status']}")
    if inv.get("collection_method") != "send_invoice":
        raise RehearsalError(f"invoice collection method is {inv.get('collection_method')}, expected send_invoice")
    if not (inv.get("footer_text") or "").startswith(FOOTER_PREFIX):
        raise RehearsalError(f"invoice footer_text does not start with '{FOOTER_PREFIX}': {inv.get('footer_text')}")
    say(f"net-30 invoice {inv['stripe_invoice_id']} verified and sent (not paid): ledger "
        f"{inv['ledger_quantity']:,} tokens, total {inv.get('invoice_total_cents')} cents")

    stripe_inv = invoice_reader(inv["stripe_invoice_id"])
    if stripe_inv["status"] != "open" or stripe_inv["collection_method"] != "send_invoice":
        raise RehearsalError(f"Stripe invoice is {stripe_inv['status']}/{stripe_inv['collection_method']}, "
                             "expected open/send_invoice")
    if not (stripe_inv.get("footer") or "").startswith(FOOTER_PREFIX):
        raise RehearsalError(f"Stripe invoice footer missing the verified text: {stripe_inv.get('footer')}")
    say(f"Stripe invoice is open; footer read back: {stripe_inv['footer']}; custom fields {stripe_inv['custom_fields']}")

    res = _ok(client.get("/api/v1/audit/verify"), "audit verify")
    if not (res["calls"]["ok"] and res["audit"]["ok"]):
        raise RehearsalError(f"audit chains broken: calls.ok={res['calls']['ok']} audit.ok={res['audit']['ok']}")
    say("call ledger and audit chains verify")
    say(f"prepared company {COMPANY}: sign in as {email} (password: same as DEMO_PASSWORD)")
    return clock.now() - start


def pick_key(env=os.environ) -> str:
    return (env.get("SELF_SERVE_STRIPE_KEY") or env.get("STRIPE_SECRET_KEY") or "").strip()


def demo_email(env=os.environ) -> str:
    return (env.get("SELF_SERVE_DEMO_EMAIL") or "").strip() or DEFAULT_EMAIL


def main() -> int:
    key = pick_key()
    if not key:
        print("SELF-SERVE REHEARSAL FAILED: set SELF_SERVE_STRIPE_KEY (or STRIPE_SECRET_KEY) in .env", file=sys.stderr)
        return 1
    if "_live_" in key:
        print("SELF-SERVE REHEARSAL FAILED: refusing a live Stripe key", file=sys.stderr)
        return 1
    from app.config import settings  # DEMO_PASSWORD (min 12 characters), as `make rehearse` uses it
    try:
        with httpx.Client(base_url=BASE_URL, timeout=60) as client:
            elapsed = run(client, stripe_key=key, password=settings.demo_password, email=demo_email())
    except RehearsalError as exc:
        print(f"SELF-SERVE REHEARSAL FAILED: {exc}", file=sys.stderr)
        return 1
    except httpx.HTTPError as exc:
        print(f"SELF-SERVE REHEARSAL FAILED: cannot reach {BASE_URL} ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(f"SELF-SERVE REHEARSAL OK in {int(elapsed)}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
