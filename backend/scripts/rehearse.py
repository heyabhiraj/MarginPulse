"""End-to-end rehearsal of the Margin Guard demo against a running API (dev, DEMO_CONSOLE=true).

Run: cd backend && ../.venv/bin/python -m scripts.rehearse     (MP_URL overrides http://localhost:8000)
Prints one line per step, `REHEARSAL OK in Ns` on success; exits 1 with the last observed state on timeout/failure.
"""
import os
import sys
import time
from typing import Callable

import httpx

BASE_URL = os.environ.get("MP_URL", "http://localhost:8000")
BLUEFIN, LANTERN, NORTHWIND = "cc_bluefin", "cc_lantern", "cc_northwind"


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


def wait_stripe_sync(client: httpx.Client, clock: Clock, timeout: float = 300, interval: float = 10) -> None:
    def fetch():
        return _ok(client.get("/api/v1/demo/stripe-sync"), "stripe-sync")["customers"]
    poll(fetch, lambda cs: bool(cs) and all(c["ok"] for c in cs), what="Stripe meter sync", timeout=timeout,
         interval=interval, clock=clock,
         describe=lambda cs: ", ".join(f"{c['external_ref']}={'ok' if c['ok'] else 'pending'}" for c in cs))
    say("Stripe usage matches the ledger for every customer")


def customer_ids(client: httpx.Client) -> dict[str, str]:
    rows = _ok(client.get("/api/v1/margin/customers"), "margin customers")["customers"]
    return {r["external_ref"]: r["end_customer_id"] for r in rows}


def inject_duplicate(client: httpx.Client, bluefin_id: str, minutes: int = 20) -> None:
    _ok(client.post("/api/v1/demo/inject-duplicate", json={"end_customer_id": bluefin_id, "minutes": minutes}),
        "inject-duplicate")
    say(f"injected {minutes} duplicate minutes on Bluefin")


def advance_clock(client: httpx.Client) -> None:
    _ok(client.post("/api/v1/demo/advance-clock"), "advance-clock")
    say("test clock advanced past the period end")


def invoice_statuses(client: httpx.Client, ids: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """Latest invoice status and id per external_ref."""
    by_id = {v: k for k, v in ids.items()}
    statuses: dict[str, str] = {}
    invoice_ids: dict[str, str] = {}
    for item in _ok(client.get("/api/v1/invoices"), "invoices")["items"]:  # newest first
        ref = by_id.get(item["end_customer_id"])
        if ref and ref not in statuses:
            statuses[ref], invoice_ids[ref] = item["status"], item["stripe_invoice_id"]
    return statuses, invoice_ids


def wait_invoices(client: httpx.Client, ids: dict[str, str], expect: dict[str, str], clock: Clock, *, what: str,
                  timeout: float = 300, interval: float = 5) -> dict[str, str]:
    def fetch():
        return invoice_statuses(client, ids)
    statuses, invoice_ids = poll(
        fetch, lambda s: all(s[0].get(ref) == st for ref, st in expect.items()), what=what, timeout=timeout,
        interval=interval, clock=clock, describe=lambda s: ", ".join(f"{k}={v}" for k, v in sorted(s[0].items())))
    return invoice_ids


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
    wait_stripe_sync(client, clock)
    ids = customer_ids(client)
    if BLUEFIN not in ids:
        raise RehearsalError("Bluefin not found; run `make demo-reset` first")
    inject_duplicate(client, ids[BLUEFIN])
    say(f"waiting {int(settle_seconds)}s for the duplicate to reach Stripe")
    clock.sleep(settle_seconds)
    advance_clock(client)
    inv = wait_invoices(client, ids, {BLUEFIN: "held", LANTERN: "paid", NORTHWIND: "paid"}, clock,
                        what="Bluefin held and others paid")
    say("Bluefin invoice held; Lantern and Northwind paid")
    correct(client, inv[BLUEFIN])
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
