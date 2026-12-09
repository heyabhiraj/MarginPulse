import hashlib
import json
import logging
from decimal import Decimal
import os

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.models import MeterOutbox, StripeCustomer, UsageEvent

logger = logging.getLogger(__name__)
PRICES = {
    "customer_analysis": settings.customer_analysis_unit_price,
    "unit_economics": settings.customer_analysis_unit_price,
    "pricing_simulation": settings.pricing_simulation_price,
    "leakage_report": settings.leakage_report_price,
}


def hash_api_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def request_fingerprint(operation_type: str, payload: object) -> str:
    if isinstance(payload, bytes):
        serialized = payload
    else:
        serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    return hashlib.sha256(operation_type.encode("utf-8") + b"\0" + serialized).hexdigest()


def record_usage(
    db: Session,
    *,
    customer_id: str,
    operation_id: str,
    operation_type: str,
    quantity: int,
    idempotency_key: str,
    request_hash: str,
    result_json: str,
    analysis_id: str | None = None,
) -> tuple[UsageEvent, bool]:
    existing = db.scalar(select(UsageEvent).where(
        UsageEvent.customer_id == customer_id,
        UsageEvent.idempotency_key == idempotency_key,
    ))
    if existing:
        if existing.operation_type != operation_type:
            raise ValueError("Idempotency-Key was already used for a different operation")
        if existing.request_hash != "legacy" and existing.request_hash != request_hash:
            raise ValueError("Idempotency-Key was already used with a different request")
        return existing, False
    event = UsageEvent(
        customer_id=customer_id,
        operation_id=operation_id,
        operation_type=operation_type,
        quantity=quantity,
        unit_price=PRICES[operation_type],
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        result_json=result_json,
        analysis_id=analysis_id,
    )
    db.add(event)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(select(UsageEvent).where(
            UsageEvent.customer_id == customer_id,
            UsageEvent.idempotency_key == idempotency_key,
        ))
        if existing and existing.operation_type == operation_type and (
            existing.request_hash == "legacy" or existing.request_hash == request_hash
        ):
            return existing, False
        if existing:
            raise ValueError("Idempotency-Key was already used with a different operation or request")
        raise
    db.add(MeterOutbox(usage_event_id=event.id))
    return event, True


def flush_meter_outbox(db: Session) -> int:
    if not settings.stripe_secret_key:
        return 0
    try:
        import stripe
        stripe.api_key = settings.stripe_secret_key
    except ImportError:
        logger.warning("Stripe SDK unavailable; meter events remain queued")
        return 0

    sent = 0
    pending = db.scalars(select(MeterOutbox).where(MeterOutbox.status == "pending").limit(100)).all()
    for item in pending:
        item.attempts += 1
        event = item.usage
        billing_customer = db.get(StripeCustomer, event.customer_id)
        if not billing_customer:
            item.last_error = "Stripe customer is not linked yet"
            continue
        try:
            stripe.billing.MeterEvent.create(
                event_name=settings.stripe_meter_event_name,
                payload={
                    "value": str(int(Decimal(str(event.unit_price)) * event.quantity * 100)),
                    "stripe_customer_id": billing_customer.stripe_customer_id,
                },
                identifier=f"usage-{event.id}",
            )
            item.status = "sent"
            event.billing_status = "submitted"
            item.last_error = None
            sent += 1
        except Exception as exc:
            item.last_error = str(exc)[:1000]
            logger.warning("Unable to submit meter event %s: %s", event.id, exc)
    db.commit()
    return sent


def configured_api_key() -> str:
    return os.getenv("DEMO_API_KEY", settings.demo_api_key)
