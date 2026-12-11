import importlib.util
from pathlib import Path
from datetime import datetime, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy import create_engine

from app.billing import hash_api_key
from app.database import Base
from app.models import APIKey, UsageEvent

API_KEY = "test-api-key-for-tests"
MCP_SERVER_PATH = Path(__file__).resolve().parents[2] / "mcp-server" / "server.py"


@pytest.fixture()
def mcp_server(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    test_session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with test_session() as db:
        db.add(APIKey(customer_id="tenant-a", key_hash=hash_api_key(API_KEY)))
        db.commit()
    spec = importlib.util.spec_from_file_location("marginpulse_test_mcp", MCP_SERVER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "SessionLocal", test_session)
    yield module, test_session
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_unit_economics_uses_distinct_billable_operation_and_required_key(mcp_server):
    module, test_session = mcp_server
    row = {
        "customer_id": "c1", "customer_name": "Acme", "revenue": 100,
        "infrastructure_cost": 10, "ai_api_cost": 20, "storage_cost": 5,
        "processing_cost": 5, "usage_units": 10,
    }
    with pytest.raises(TypeError):
        module.calculate_unit_economics(row, api_key=API_KEY)
    result = module.calculate_unit_economics(row, idempotency_key="unit-1", api_key=API_KEY)
    retry = module.calculate_unit_economics(row, idempotency_key="unit-1", api_key=API_KEY)
    assert result["result"]["contribution_margin"] == 60
    assert retry["duplicate"] is True
    with pytest.raises(ValueError, match="different operation"):
        module.analyze_customer_margin([row], idempotency_key="unit-1", api_key=API_KEY)
    changed = {**row, "revenue": 101}
    with pytest.raises(ValueError, match="different request"):
        module.calculate_unit_economics(changed, idempotency_key="unit-1", api_key=API_KEY)
    with test_session() as db:
        event = db.scalar(select(UsageEvent))
        assert event.operation_type == "unit_economics"
        assert event.quantity == 1
        event.request_hash = "legacy"
        db.commit()
    legacy_retry = module.calculate_unit_economics(
        {**row, "revenue": 101}, idempotency_key="unit-1", api_key=API_KEY,
    )
    assert legacy_retry["duplicate"] is True
    assert legacy_retry["result"] == result["result"]


def test_revoked_api_key_cannot_call_mcp_tools(mcp_server):
    module, test_session = mcp_server
    with test_session() as db:
        key = db.scalar(select(APIKey))
        key.revoked_at = datetime.now(timezone.utc)
        db.commit()
    with pytest.raises(ValueError, match="valid MarginPulse API key"):
        module.analyze_customer_margin(
            [{"customer_id": "c1", "revenue": 100}],
            idempotency_key="revoked-key",
            api_key=API_KEY,
        )


# --- deal-desk tools: agents may look up margin and propose, never approve ---

@pytest.fixture()
def desk(db_engine, db, tenant, fake_stripe, monkeypatch):
    from tests.factories import add_calls
    add_calls(db, tenant.customers["bluefin"], minutes=40_120, cost_micros_per_min=125_000, calls=40)
    session_factory = sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)
    spec = importlib.util.spec_from_file_location("marginpulse_test_mcp_desk", MCP_SERVER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "SessionLocal", session_factory)
    monkeypatch.setattr(module, "_gateway", lambda tenant_id: fake_stripe)
    monkeypatch.setattr(module, "_now", lambda: datetime(2026, 12, 12, tzinfo=timezone.utc))
    return module, tenant, fake_stripe, session_factory


def test_propose_discount_below_floor_is_blocked_and_marked_agent(desk):
    from app.models import DealRequest
    module, tenant, fake, sf = desk
    result = module.propose_discount("cc_bluefin", 10, api_key=tenant.api_key)
    assert result["status"] == "blocked"
    assert result["explanation"].startswith("Bluefin Health's calls cost $0.125/min")
    assert result["effective_at"] is None
    assert tenant.api_key not in str(result)
    with sf() as s:
        deal = s.get(DealRequest, result["deal_id"])
        assert deal.requester_kind == "agent" and deal.requested_by == "agent:mcp"
    assert not [n for n, _ in fake.calls if n in ("create_coupon", "apply_coupon")]


def test_mcp_acts_as_an_agent_in_the_audit(desk):
    from app.models import AuditEvent
    module, tenant, fake, sf = desk
    blocked = module.propose_discount("cc_bluefin", 10, api_key=tenant.api_key)
    applied = module.propose_reprice("cc_bluefin", "premium", api_key=tenant.api_key)
    with sf() as s:
        events = {e.subject_id: e for e in s.query(AuditEvent).filter(AuditEvent.subject_type == "deal")}
    for deal_id in (blocked["deal_id"], applied["deal_id"]):
        assert (events[deal_id].actor, events[deal_id].actor_kind) == ("agent:mcp", "agent")


def test_propose_reprice_applies_with_effective_date(desk):
    module, tenant, fake, sf = desk
    result = module.propose_reprice("cc_bluefin", "premium", api_key=tenant.api_key)
    assert result["status"] == "applied" and isinstance(result["effective_at"], int)


def test_get_margin_reports_snapshot_and_basis(desk):
    module, tenant, fake, sf = desk
    result = module.get_margin("cc_bluefin", api_key=tenant.api_key)
    assert result["status"] == "below_floor" and result["minutes"] == 40_120
    assert result["basis"]["micros_per_min"] == 125_000 and result["min_price_micros_per_min"] == 166_667


def test_unknown_customer_and_validation_errors_are_dicts(desk):
    module, tenant, fake, sf = desk
    assert module.propose_discount("cc_nope", 10, api_key=tenant.api_key) == {"status": "error", "error": "unknown customer 'cc_nope'"}
    assert module.get_margin("cc_nope", api_key=tenant.api_key)["status"] == "error"
    bad = module.propose_discount("cc_bluefin", 0, api_key=tenant.api_key)
    assert bad["status"] == "error" and "percent_off" in bad["error"]
    assert module.propose_reprice("cc_bluefin", "nope", api_key=tenant.api_key)["status"] == "error"


def test_stripe_not_configured_returns_error(desk, monkeypatch):
    from fastapi import HTTPException
    module, tenant, fake, sf = desk
    def missing(tenant_id):
        raise HTTPException(status_code=503, detail="Stripe is not configured")
    monkeypatch.setattr(module, "_gateway", missing)
    assert module.propose_discount("cc_bluefin", 10, api_key=tenant.api_key) == {"status": "error", "error": "Stripe is not configured"}
    assert module.get_margin("cc_bluefin", api_key=tenant.api_key)["status"] == "below_floor"


def test_agents_have_no_approval_path(desk):
    import asyncio
    module, *_ = desk
    assert not hasattr(module, "approve_override")
    names = [t.name for t in asyncio.run(module.mcp.list_tools())]
    assert {"get_margin", "propose_discount", "propose_reprice"} <= set(names)
    assert not [n for n in names if any(w in n for w in ("approve", "override", "retry"))]
