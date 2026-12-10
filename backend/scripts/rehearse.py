"""End-to-end rehearsal of the Margin Guard demo against a running API (dev, DEMO_CONSOLE=true).

Walks the stage journey: simulate calls, wait for Stripe to hold every minute, make the three Deal Desk changes
(Bluefin 10% off → blocked, Lantern 30% off forever → applied, Bluefin → Premium from the next period), inject 20
duplicate minutes, advance the test clock across the period end, then check Bluefin is held for exactly the
duplicate, correct it, and check Lantern paid with its discount and Northwind paid. Needs a fresh `make demo-reset`
(three customers on one test clock, no deals yet): the deals are real and are not undone.

Run: cd backend && ../.venv/bin/python -m scripts.rehearse     (MP_URL overrides http://localhost:8000)
Prints one line per step, `REHEARSAL OK in Ns` on success; exits 1 with the last observed state on timeout/failure.
"""
import os
import sys
import time
from datetime import datetime, timezone
from typing import Callable

import httpx

from app.money import graduated_charge_cents, tiers_from_json

BASE_URL = os.environ.get("MP_URL", "http://localhost:8000")
BLUEFIN, LANTERN, NORTHWIND = "cc_bluefin", "cc_lantern", "cc_northwind"
INJECTED_MINUTES = 20
LANTERN_PERCENT_OFF = 30


class RehearsalError(Exception):
    pass


class Clock:
    """Injectable time source so tests run instantly."""

    def __init__(self, sleep: Callable[[float], None] = time.sleep, now: Callable[[], float] = time.monotonic):
        self.sleep, self.now = sleep, now


def say(msg: str) -> None:
    print(f"[rehearse] {msg}", flush=True)


def _ok(resp: httpx.Response, what: str) -> dict:
    if resp.status_code >= 400:
        raise RehearsalError(f"{what} failed: HTTP {resp.status_code}")
    return resp.json()


def poll(fetch: Callable[[], object], done: Callable[[object], bool], *, what: str, timeout: float,
         interval: float, clock: Clock, describe: Callable[[object], str] = str):
    deadline = clock.now() + timeout
    while True:
        state = fetch()
        if done(state):
            return state
        if clock.now() >= deadline:
            raise RehearsalError(f"timeout waiting for {what}; last state: {describe(state)}")
        clock.sleep(interval)


def login(client: httpx.Client, email: str, password: str) -> None:
    _ok(client.post("/api/v1/auth/login", json={"email": email, "password": password}), "login")
    say(f"signed in as {email}")


def simulate(client: httpx.Client, clock: Clock, timeout: float = 300, interval: float = 2) -> None:
    _ok(client.post("/api/v1/demo/simulate"), "simulate")

    def fetch():
        return _ok(client.get("/api/v1/demo/progress"), "progress")
    snap = poll(fetch, lambda s: not s["running"], what="simulation", timeout=timeout, interval=interval,
                clock=clock, describe=lambda s: f"{s.get('calls_done')}/{s.get('calls_total')} calls")
    if snap.get("error"):
        raise RehearsalError(f"simulation error: {snap['error']}")
    say(f"simulated {snap.get('calls_done')} calls")


def wait_stripe_sync(client: httpx.Client, clock: Clock, timeout: float = 300,
                     interval: float = 10) -> dict[str, dict]:
    """Wait until Stripe holds exactly the ledger's minutes; returns the sync row per external_ref."""
    def fetch():
        return _ok(client.get("/api/v1/demo/stripe-sync"), "stripe-sync")["customers"]
    rows = poll(fetch, lambda cs: bool(cs) and all(c["ok"] for c in cs), what="Stripe meter sync", timeout=timeout,
                interval=interval, clock=clock,
                describe=lambda cs: ", ".join(f"{c['external_ref']}={'ok' if c['ok'] else 'pending'}" for c in cs))
    say("Stripe usage matches the ledger for every customer")
    return {r["external_ref"]: r for r in rows}


def customers(client: httpx.Client) -> tuple[dict[str, dict], dict]:
    """Margin rows per external_ref, and the billing period ({start, end}) the clock advance crosses."""
    body = _ok(client.get("/api/v1/margin/customers"), "margin customers")
    return {r["external_ref"]: r for r in body["customers"]}, body.get("period") or {}


def plans(client: httpx.Client) -> dict[str, dict]:
    return {p["plan_key"]: p for p in _ok(client.get("/api/v1/plans"), "plans")["plans"]}


def _day(ts: int | None) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d") if ts else "?"


def _usd(cents: int) -> str:
    return f"{'-' if cents < 0 else ''}${abs(cents) / 100:,.2f}"


def submit_deal(client: httpx.Client, body: dict, what: str) -> dict:
    return _ok(client.post("/api/v1/deals", json=body), what)


def make_deals(client: httpx.Client, ids: dict[str, str], period_end: int | None) -> None:
    """The Deal Desk steps of the stage journey, through the same API the dashboard uses."""
    blocked = submit_deal(client, {"end_customer_id": ids[BLUEFIN], "kind": "discount", "percent_off": 10,
                                   "duration": "once"}, "Bluefin 10% discount")
    if blocked["status"] != "blocked" or blocked.get("stripe_object_id"):
        raise RehearsalError(f"Bluefin 10% discount: expected blocked with nothing sent to Stripe, got "
                             f"status={blocked['status']} stripe_object_id={blocked.get('stripe_object_id')}")
    say("Bluefin 10% discount blocked by the margin floor (R1); nothing sent to Stripe")

    lantern = submit_deal(client, {"end_customer_id": ids[LANTERN], "kind": "discount",
                                   "percent_off": LANTERN_PERCENT_OFF, "duration": "forever"},
                          f"Lantern {LANTERN_PERCENT_OFF}% discount")
    if lantern["status"] != "applied" or not lantern.get("stripe_object_id"):
        raise RehearsalError(f"Lantern {LANTERN_PERCENT_OFF}% discount: expected applied with a coupon, got "
                             f"status={lantern['status']} stripe_object_id={lantern.get('stripe_object_id')}")
    say(f"Lantern {LANTERN_PERCENT_OFF}% forever discount applied (coupon {lantern['stripe_object_id']} "
        "on the subscription)")

    reprice = submit_deal(client, {"end_customer_id": ids[BLUEFIN], "kind": "reprice", "plan_key": "premium"},
                          "Bluefin reprice")
    if reprice["status"] != "applied" or not reprice.get("stripe_object_id"):
        raise RehearsalError(f"Bluefin reprice: expected applied with a subscription schedule, got "
                             f"status={reprice['status']} stripe_object_id={reprice.get('stripe_object_id')}")
    if reprice.get("effective_at") != period_end:
        raise RehearsalError(f"Bluefin reprice takes effect {reprice.get('effective_at')} "
                             f"({_day(reprice.get('effective_at'))}), not at the period end {period_end} "
                             f"({_day(period_end)}) that the clock advance crosses")
    say(f"Bluefin moved to premium from {_day(reprice['effective_at'])} (schedule {reprice['stripe_object_id']}, "
        f"notice due {_day(reprice.get('notice_due_at'))})")


def inject_duplicate(client: httpx.Client, bluefin_id: str, minutes: int = INJECTED_MINUTES) -> None:
    _ok(client.post("/api/v1/demo/inject-duplicate", json={"end_customer_id": bluefin_id, "minutes": minutes}),
        "inject-duplicate")
    say(f"injected {minutes} duplicate minutes on Bluefin")


def advance_clock(client: httpx.Client) -> None:
    _ok(client.post("/api/v1/demo/advance-clock"), "advance-clock")
    say("test clock advanced past the period end")


def invoice_statuses(client: httpx.Client, ids: dict[str, str]) -> tuple[dict[str, str], dict[str, dict]]:
    """Latest invoice status and invoice row per external_ref."""
    by_id = {v: k for k, v in ids.items()}
    statuses: dict[str, str] = {}
    items: dict[str, dict] = {}
    for item in _ok(client.get("/api/v1/invoices"), "invoices")["items"]:  # newest first
        ref = by_id.get(item["end_customer_id"])
        if ref and ref not in statuses:
            statuses[ref], items[ref] = item["status"], item
    return statuses, items


def wait_invoices(client: httpx.Client, ids: dict[str, str], expect: dict[str, str], clock: Clock, *, what: str,
                  timeout: float = 300, interval: float = 5) -> dict[str, dict]:
    def fetch():
        return invoice_statuses(client, ids)
    def describe(state) -> str:  # a held row also shows why (its diff), e.g. an ambiguous usage line
        return ", ".join(f"{k}={v}" + (f" {state[1][k]['diff_json']}" if v == "held" and state[1][k].get("diff_json")
                                       else "") for k, v in sorted(state[0].items()))
    statuses, items = poll(
        fetch, lambda s: all(s[0].get(ref) == st for ref, st in expect.items()), what=what, timeout=timeout,
        interval=interval, clock=clock, describe=describe)
    return items


def check_bluefin_held(item: dict, *, ledger_minutes: int, injected: int, tiers: list[dict]) -> None:
    """The hold must be exactly the injected duplicate, priced on the plan the period was billed on."""
    priced = tiers_from_json(tiers)
    expected = {"stripe_quantity": ledger_minutes + injected, "ledger_quantity": ledger_minutes,
                "delta_minutes": injected,
                "delta_cents": graduated_charge_cents(ledger_minutes + injected, priced)
                - graduated_charge_cents(ledger_minutes, priced)}
    diff = item.get("diff_json") or {}
    wrong = [k for k, v in expected.items() if diff.get(k) != v]
    if wrong:
        raise RehearsalError(f"Bluefin held with diff {diff}, expected {expected} (mismatch in {', '.join(wrong)})")
    say(f"Bluefin invoice held: Stripe {expected['stripe_quantity']:,} min vs ledger {ledger_minutes:,}: "
        f"{injected:+} min, {expected['delta_cents']:+} cents = {_usd(expected['delta_cents'])} (diff {diff})")


def check_lantern_discount(item: dict, *, platform_fee_cents: int, percent_off: int) -> None:
    """Lantern's renewal (usage + next period's platform fee) must carry its forever coupon."""
    subtotal = (item.get("stripe_amount_cents") or 0) + (item.get("correction_cents") or 0) + platform_fee_cents
    total = item.get("invoice_total_cents")
    if not subtotal or total is None:
        raise RehearsalError(f"Lantern invoice amounts missing: subtotal={subtotal} total={total}")
    observed = round(100 * (subtotal - total) / subtotal)
    if observed != percent_off:
        raise RehearsalError(f"Lantern paid {total} cents on a {subtotal}-cent renewal ({observed}% off), "
                             f"expected its {percent_off}% discount")
    say(f"Lantern paid with {observed}% off: {_usd(total)} on a {_usd(subtotal)} renewal")


def correct(client: httpx.Client, invoice_id: str) -> None:
    _ok(client.post(f"/api/v1/invoices/{invoice_id}/correct"), "correct")
    say("applied correction to Bluefin's held invoice")


def verify_audit(client: httpx.Client) -> None:
    res = _ok(client.get("/api/v1/audit/verify"), "audit verify")
    if not (res["calls"]["ok"] and res["audit"]["ok"]):
        raise RehearsalError(f"audit chains broken: calls.ok={res['calls']['ok']} audit.ok={res['audit']['ok']}")
    say("call ledger and audit chains verify")


def run(client: httpx.Client, *, email: str, password: str, clock: Clock | None = None,
        settle_seconds: float = 60) -> float:
    clock = clock or Clock()
    start = clock.now()
    login(client, email, password)
    simulate(client, clock)
    sync = wait_stripe_sync(client, clock)
    rows, period = customers(client)
    missing = [ref for ref in (BLUEFIN, LANTERN, NORTHWIND) if ref not in rows or ref not in sync]
    if missing:
        raise RehearsalError(f"{', '.join(missing)} not found; run `make demo-reset` first")
    ids = {ref: row["end_customer_id"] for ref, row in rows.items()}
    catalog = plans(client)
    bluefin_plan, lantern_plan = catalog[rows[BLUEFIN]["plan_key"]], catalog[rows[LANTERN]["plan_key"]]
    make_deals(client, ids, period.get("end"))
    inject_duplicate(client, ids[BLUEFIN])
    say(f"waiting {int(settle_seconds)}s for the duplicate to reach Stripe")
    clock.sleep(settle_seconds)
    advance_clock(client)
    inv = wait_invoices(client, ids, {BLUEFIN: "held", LANTERN: "paid", NORTHWIND: "paid"}, clock,
                        what="Bluefin held and others paid")
    check_bluefin_held(inv[BLUEFIN], ledger_minutes=int(sync[BLUEFIN]["ledger_minutes"]),
                       injected=INJECTED_MINUTES, tiers=bluefin_plan["tiers"])
    check_lantern_discount(inv[LANTERN], platform_fee_cents=lantern_plan["platform_fee_cents"],
                           percent_off=LANTERN_PERCENT_OFF)
    say("Northwind paid")
    correct(client, inv[BLUEFIN]["stripe_invoice_id"])
    wait_invoices(client, ids, {BLUEFIN: "paid"}, clock, what="Bluefin paid after correction")
    say("Bluefin invoice paid")
    verify_audit(client)
    return clock.now() - start


def main() -> int:
    from app.config import settings
    try:
        with httpx.Client(base_url=BASE_URL, timeout=30) as client:
            elapsed = run(client, email=settings.demo_email, password=settings.demo_password)
    except RehearsalError as exc:
        print(f"REHEARSAL FAILED: {exc}", file=sys.stderr)
        return 1
    except httpx.HTTPError as exc:
        print(f"REHEARSAL FAILED: cannot reach {BASE_URL} ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(f"REHEARSAL OK in {int(elapsed)}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
