import json
import os
import uuid

from sqlalchemy import select

from app.analytics import (
    analyze_customers,
    calculate_unit_economics as calculate_unit_economics_service,
    detect_margin_leakage as detect_margin_leakage_service,
    simulate_pricing as simulate_pricing_service,
)
from app.billing import configured_api_key, hash_api_key, record_usage, request_fingerprint
from app.database import SessionLocal
from app.main import initialize_database
from app.models import APIKey, UsageEvent
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("MarginPulse")


def _tenant(api_key: str | None) -> str:
    provided_key = api_key or os.getenv("MCP_API_KEY") or configured_api_key()
    with SessionLocal() as db:
        key = db.scalar(select(APIKey).where(APIKey.key_hash == hash_api_key(provided_key), APIKey.revoked_at.is_(None)))
        if not key:
            raise ValueError("A valid MarginPulse API key is required")
        return key.customer_id


def _record(
    customer_id: str,
    kind: str,
    quantity: int,
    result: dict | list,
    idempotency_key: str,
    request_payload: object,
) -> dict:
    operation_id = str(uuid.uuid4())
    if not idempotency_key or not idempotency_key.strip() or len(idempotency_key) > 255:
        raise ValueError("A non-empty idempotency key of at most 255 characters is required")
    key = idempotency_key
    payload_hash = request_fingerprint(kind, request_payload)
    with SessionLocal() as db:
        existing = db.scalar(select(UsageEvent).where(UsageEvent.customer_id == customer_id, UsageEvent.idempotency_key == key))
        if existing:
            if existing.operation_type != kind:
                raise ValueError("Idempotency key was already used for a different operation")
            if existing.request_hash != "legacy" and existing.request_hash != payload_hash:
                raise ValueError("Idempotency key was already used with a different request")
            return {"operation_id": existing.operation_id, "result": json.loads(existing.result_json), "duplicate": True}
        event, created = record_usage(
            db, customer_id=customer_id, operation_id=operation_id, operation_type=kind,
            quantity=quantity, idempotency_key=key, request_hash=payload_hash, result_json=json.dumps(result),
        )
        db.commit()
        return {
            "operation_id": event.operation_id,
            "result": result if created else json.loads(event.result_json),
            "duplicate": not created,
        }


@mcp.tool()
def analyze_customer_margin(rows: list[dict], idempotency_key: str, api_key: str | None = None) -> dict:
    """Analyze customer revenue, variable cost, and contribution margin."""
    customer_id = _tenant(api_key)
    analysis = analyze_customers(rows)
    return _record(customer_id, "customer_analysis", len(analysis["customers"]), analysis, idempotency_key, rows)


@mcp.tool()
def detect_margin_leakage(rows: list[dict], idempotency_key: str, api_key: str | None = None) -> dict:
    """Find negative margins, high cost ratios, high-usage low-margin accounts, and major cost categories."""
    customer_id = _tenant(api_key)
    customers = analyze_customers(rows)["customers"]
    insights = detect_margin_leakage_service(customers)
    return _record(customer_id, "leakage_report", 1, insights, idempotency_key, rows)


@mcp.tool()
def calculate_unit_economics(row: dict, idempotency_key: str, api_key: str | None = None) -> dict:
    """Calculate revenue and cost per usage unit for one customer."""
    customer_id = _tenant(api_key)
    result = calculate_unit_economics_service(row)
    return _record(customer_id, "unit_economics", 1, result, idempotency_key, row)


@mcp.tool()
def simulate_pricing(rows: list[dict], price_increase_pct: float, idempotency_key: str, api_key: str | None = None) -> dict:
    """Estimate margins after a price increase, assuming usage and costs remain unchanged."""
    customer_id = _tenant(api_key)
    result = simulate_pricing_service(rows, price_increase_pct)
    return _record(customer_id, "pricing_simulation", 1, result, idempotency_key, {"rows": rows, "price_increase_pct": price_increase_pct})


if __name__ == "__main__":
    initialize_database()
    mcp.run()
