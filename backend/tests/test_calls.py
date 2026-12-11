def call(i="c1", customer="cc_bluefin", seconds=412, **over):
    body = {"call_id": i, "customer": customer, "started_at": "2026-12-10T14:03:11Z", "duration_seconds": seconds,
            "costs": {"stt": "0.0690", "llm": "0.3795", "tts": "0.3105", "telephony": "0.1035"}}
    return {**body, **over}


def post(api, calls, key="aurva-test-key"):
    return api.post("/api/v1/calls", json={"calls": calls}, headers={"X-API-Key": key})


def test_accepts_and_computes_billable_minutes(api, tenant):
    r = post(api, [call()]).json()["results"][0]
    assert r == {"call_id": "c1", "status": "accepted", "billable_minutes": 7, "error": None}


def test_resend_is_duplicate_and_changed_payload_is_rejected(api, tenant):
    post(api, [call()])
    assert post(api, [call()]).json()["results"][0]["status"] == "duplicate"
    changed = post(api, [call(seconds=500)]).json()["results"][0]
    assert changed["status"] == "rejected" and changed["error"] == "call_id already recorded with different data"


def test_duplicate_call_id_within_one_batch(api, tenant):
    statuses = [r["status"] for r in post(api, [call(), call()]).json()["results"]]
    assert statuses == ["accepted", "duplicate"]


def test_partial_success(api, tenant):
    results = post(api, [call("ok"), call("bad", customer="cc_unknown"), call("neg", costs={"stt": "-1", "llm": "0", "tts": "0", "telephony": "0"})]).json()["results"]
    assert [r["status"] for r in results] == ["accepted", "rejected", "rejected"]
    assert results[1]["error"] == "unknown customer 'cc_unknown'"


def test_short_call_is_free(api, tenant):
    assert post(api, [call(seconds=9)]).json()["results"][0]["billable_minutes"] == 0


def test_future_call_rejected(api, tenant):
    r = post(api, [call("f", started_at="2026-12-20T00:06:00Z")]).json()["results"][0]   # get_now = 2026-12-20T00:00Z
    assert r["status"] == "rejected" and r["error"] == "started_at is in the future"


def test_batch_limit(api, tenant):
    assert post(api, [call(str(i)) for i in range(501)]).status_code == 413


def test_calls_extend_the_chain(api, tenant, db):
    from app.chain import verify_chain
    post(api, [call("a"), call("b")])
    assert verify_chain(db, tenant_id="aurva", chain="calls").length == 2


def test_requires_auth(api, tenant):
    assert post(api, [call()], key="wrong").status_code == 401


def test_naive_started_at_rejected(api, tenant):
    r = post(api, [call(started_at="2026-12-10T14:03:11")]).json()["results"][0]
    assert r["status"] == "rejected" and r["error"] == "started_at must include a timezone"


def test_first_call_at_set_once_and_audited(api, tenant, db):
    from sqlalchemy import select
    from app.models import AuditEvent, MarginPolicy
    post(api, [call("a")])
    db.expire_all()
    first = db.get(MarginPolicy, "aurva").first_call_at
    assert first is not None
    post(api, [call("b")])
    db.expire_all()
    assert db.get(MarginPolicy, "aurva").first_call_at == first
    events = db.scalars(select(AuditEvent).where(AuditEvent.action == "calls.ingested")).all()
    assert len(events) == 2 and events[0].actor == "api:Test key"


def test_session_identifies_the_user_not_just_the_tenant(api, tenant, db):
    from starlette.requests import Request
    from app.deps import current_principal
    api.login("sales@aurva.example")
    me = api.get("/api/v1/auth/me").json()
    assert me["email"] == "sales@aurva.example" and me["role"] == "deal_desk"
    token = api.cookies.get("marginpulse_session")
    req = Request({"type": "http", "headers": [(b"cookie", f"marginpulse_session={token}".encode())]})
    p = current_principal(req, None, db)
    assert p.role == "deal_desk" and p.actor == "sales@aurva.example" and p.kind == "user"
    api.cookies.clear()  # a cookie would key the (global-DB) login rate limit on the shared tenant bucket
    assert api.login("finance@aurva.example").status_code == 200
    me = api.get("/api/v1/auth/me").json()
    assert me["email"] == "finance@aurva.example" and me["role"] == "finance_admin"


def test_empty_batch_rejected(api, tenant):
    assert post(api, []).status_code == 422
