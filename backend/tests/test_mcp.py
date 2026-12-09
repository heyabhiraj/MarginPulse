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
