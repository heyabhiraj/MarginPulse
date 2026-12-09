import json

import httpx
import pytest

from scripts import rehearse


class FakeClock(rehearse.Clock):
    def __init__(self):
        self.t = 0.0
        super().__init__(sleep=self._sleep, now=lambda: self.t)

    def _sleep(self, s):
        self.t += s


def make_client(invoice_script, calls, sync_ok=True, audit_ok=True):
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
            return httpx.Response(200, json={"customers": [{"external_ref": "cc_bluefin", "ok": ok}]})
        if p == "/api/v1/margin/customers":
            return httpx.Response(200, json={"customers": [
                {"external_ref": r, "end_customer_id": f"id_{r}"} for r in ("cc_bluefin", "cc_lantern", "cc_northwind")]})
        if p == "/api/v1/demo/inject-duplicate":
            assert json.loads(req.content) == {"end_customer_id": "id_cc_bluefin", "minutes": 20}
            return httpx.Response(200, json={})
        if p == "/api/v1/demo/advance-clock":
            return httpx.Response(200, json={})
        if p == "/api/v1/invoices":
            i = min(state["invoices"], len(invoice_script) - 1)
            state["invoices"] += 1
            return httpx.Response(200, json={"items": [
                {"end_customer_id": f"id_{r}", "stripe_invoice_id": f"in_{r}", "status": s}
                for r, s in invoice_script[i].items()]})
        if p == "/api/v1/invoices/in_cc_bluefin/correct":
            return httpx.Response(200, json={})
        if p == "/api/v1/audit/verify":
            return httpx.Response(200, json={"calls": {"ok": True}, "audit": {"ok": audit_ok}})
        return httpx.Response(404)
    return httpx.Client(base_url="http://t", transport=httpx.MockTransport(handler))


HELD = {"cc_bluefin": "held", "cc_lantern": "paid", "cc_northwind": "paid"}
PAID = {"cc_bluefin": "paid", "cc_lantern": "paid", "cc_northwind": "paid"}
WAIT = {"cc_bluefin": "waiting", "cc_lantern": "waiting", "cc_northwind": "waiting"}


def test_full_flow(capsys):
    calls = []
    client = make_client([WAIT, HELD, PAID], calls)
    elapsed = rehearse.run(client, email="a@b.c", password="x" * 12, clock=FakeClock())
    assert elapsed >= 60
    order = [c for c in calls if c not in ("GET /api/v1/demo/progress", "GET /api/v1/demo/stripe-sync",
                                           "GET /api/v1/invoices", "GET /api/v1/margin/customers")]
    assert order == ["POST /api/v1/auth/login", "POST /api/v1/demo/simulate", "POST /api/v1/demo/inject-duplicate",
                     "POST /api/v1/demo/advance-clock", "POST /api/v1/invoices/in_cc_bluefin/correct",
                     "GET /api/v1/audit/verify"]
    assert calls.index("GET /api/v1/margin/customers") > calls.index("GET /api/v1/demo/stripe-sync")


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
        rehearse.run(client, email="a@b.c", password="x" * 12, clock=FakeClock())
