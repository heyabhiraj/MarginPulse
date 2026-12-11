import dataclasses
import json
import os
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException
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
from app import deals, money
from app.deps import Principal
from app.gateways import require_gateway
from app.margin import cost_basis, customer_snapshot
from app.models import APIKey, EndCustomer, MarginPolicy, PricingPlan, UsageEvent
from app.units import tenant_unit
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


def _gateway(tenant_id: str):
    """The tenant's own Stripe gateway; HTTPException with the 409/503 message when it has none."""
    with SessionLocal() as db:
        return require_gateway(db, tenant_id)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _customer(db, tenant_id: str, customer_ref: str) -> EndCustomer | None:
    return db.scalar(select(EndCustomer).where(EndCustomer.tenant_id == tenant_id, EndCustomer.external_ref == customer_ref))


def _error(message: str) -> dict:
    return {"status": "error", "error": message}


@mcp.tool()
def get_margin(customer_ref: str, api_key: str | None = None) -> dict:
    """Current-period margin snapshot for an end customer, with the cost basis and minimum viable price."""
    tenant_id = _tenant(api_key)
    with SessionLocal() as db:
        ec = _customer(db, tenant_id, customer_ref)
        if ec is None:
            return _error(f"unknown customer '{customer_ref}'")
        pol = db.get(MarginPolicy, tenant_id)
        plan = db.scalar(select(PricingPlan).where(PricingPlan.tenant_id == tenant_id, PricingPlan.plan_key == ec.plan_key))
        if pol is None or plan is None:
            return _error("margin policy or pricing plan not configured")
        unit = tenant_unit(db, tenant_id)
        snapshot = dataclasses.asdict(customer_snapshot(db, ec=ec, policy=pol, plan=plan, unit=unit))
        basis = cost_basis(db, tenant_id=tenant_id, end_customer_id=ec.id, now=_now(), policy=pol, per=unit.per)
        return {**snapshot, "unit": dataclasses.asdict(unit), "basis": dataclasses.asdict(basis),
                "min_price_micros_per_min": money.min_price_micros(basis.micros_per_min, pol.floor_bps)}


def _propose(api_key: str | None, customer_ref: str, **request) -> dict:
    tenant_id = _tenant(api_key)
    principal = Principal(tenant_id, "agent", "agent:mcp", "integration")
    try:
        gateway = _gateway(tenant_id)
    except HTTPException as exc:
        return _error(str(exc.detail))
    with SessionLocal() as db:
        ec = _customer(db, tenant_id, customer_ref)
        if ec is None:
            return _error(f"unknown customer '{customer_ref}'")
        try:
            deal = deals.submit_request(db, gateway, principal=principal, end_customer_id=ec.id,
                                        requester_kind="agent", now=_now(), **request)
        except HTTPException as exc:
            return _error(str(exc.detail))
        item = deals.deal_item(db, deal)
        return {"deal_id": deal.id, "status": deal.status,
                "explanation": (deal.decision_json or {}).get("explanation"), "effective_at": item["effective_at"]}


@mcp.tool()
def propose_discount(customer_ref: str, percent_off: int, duration: str = "once", api_key: str | None = None) -> dict:
    """Propose a discount. The margin policy decides; an agent can never approve an override."""
    return _propose(api_key, customer_ref, kind="discount", percent_off=percent_off, duration=duration, plan_key=None)


@mcp.tool()
def propose_reprice(customer_ref: str, plan_key: str, api_key: str | None = None) -> dict:
    """Propose moving a customer to another plan, effective after the notice period."""
    return _propose(api_key, customer_ref, kind="reprice", percent_off=None, duration=None, plan_key=plan_key)


if __name__ == "__main__":
    initialize_database()
    mcp.run()
