"""Usage ingestion: validate, dedupe, hash-chain and store a company's own usage events with per-event costs."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.chain import append_link, call_payload, canonical_json
from app.models import Call, EndCustomer, MarginPolicy
from app.money import parse_usd_to_micros
from app.units import billable_units, tenant_unit
from app.ratecard import resolve_llm_usage
from app.weighting import weightings

MAX_EVENTS = 500
FUTURE_TOLERANCE = timedelta(minutes=5)
MAX_ATTRIBUTES_BYTES = 2048
MAX_MINUTES_SECONDS = 86_400
MAX_QUANTITY = 1_000_000_000
COMPONENT_RE = re.compile(r"^[a-z0-9_]{1,32}$")


class UsageRecord(BaseModel):
    event_id: str = Field(min_length=1, max_length=100)
    customer: str = Field(min_length=1, max_length=100)
    occurred_at: datetime
    quantity: int = Field(ge=0)
    costs: dict[str, str | int | float]
    attributes: dict = Field(default_factory=dict)

    @field_validator("occurred_at")
    @classmethod
    def _tz_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include a timezone")
        return value

    @field_validator("costs")
    @classmethod
    def _costs(cls, value: dict) -> dict:
        if not value:
            raise ValueError("costs must include at least one component")
        if len(value) > 10:
            raise ValueError("costs must have at most 10 components")
        for name in value:
            if not COMPONENT_RE.match(name):
                raise ValueError(f"cost component '{name}' must match [a-z0-9_]{{1,32}}")
        return value

    @field_validator("attributes")
    @classmethod
    def _attributes_size(cls, value: dict) -> dict:
        try:
            size = len(json.dumps(value, ensure_ascii=False).encode("utf-8"))
        except (TypeError, ValueError):
            raise ValueError("attributes must be JSON-serializable")
        if size > MAX_ATTRIBUTES_BYTES:
            raise ValueError(f"attributes must be at most {MAX_ATTRIBUTES_BYTES} bytes")
        return value


@dataclass
class UsageResult:
    event_id: str
    status: Literal["accepted", "duplicate", "rejected"]
    billable_units: int | None = None
    error: str | None = None


def _validation_message(exc: ValidationError) -> str:
    err = exc.errors()[0]
    msg = str(err["msg"])
    if msg.startswith("Value error, "):
        msg = msg[len("Value error, "):]
    loc = ".".join(str(part) for part in err["loc"])
    if not loc or msg.startswith(loc) or msg.startswith("costs "):
        return msg
    return f"{loc}: {msg}"


def _utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc)


def ingest_usage(db: Session, *, tenant_id: str, records: list[dict], now: datetime) -> list[UsageResult]:
    from app.models import Tenant

    tenant = db.get(Tenant, tenant_id)
    unit = tenant.usage_unit if tenant is not None else None
    if unit is None:
        raise ValueError("tenant has no usage unit")
    max_quantity = MAX_MINUTES_SECONDS if unit == "minutes" else MAX_QUANTITY

    customers = {c.external_ref: c.id for c in db.scalars(select(EndCustomer).where(EndCustomer.tenant_id == tenant_id))}
    weighted = weightings(db, tenant_id)
    per = tenant_unit(db, tenant_id).per
    wanted = [r["event_id"] for r in records if isinstance(r, dict) and isinstance(r.get("event_id"), str)]
    known: dict[str, str] = {}
    if wanted:
        for call_id, payload_hash in db.execute(
            select(Call.call_id, Call.payload_hash).where(Call.tenant_id == tenant_id, Call.call_id.in_(wanted))
        ):
            known[call_id] = payload_hash

    results: list[UsageResult] = []
    first_accepted = False
    for raw in records:
        raw_id = str(raw.get("event_id", "")) if isinstance(raw, dict) else ""
        try:
            raw = resolve_llm_usage(db, tenant_id, raw)
            rec = UsageRecord.model_validate(raw)
            if rec.quantity > max_quantity:
                raise ValueError(f"quantity must be at most {max_quantity:,}")
            micros = {}
            for name, value in rec.costs.items():
                try:
                    micros[name] = parse_usd_to_micros(value)
                except ValueError as exc:
                    raise ValueError(f"costs.{name}: {exc}") from exc
        except ValidationError as exc:
            results.append(UsageResult(raw_id, "rejected", error=_validation_message(exc)))
            continue
        except ValueError as exc:
            results.append(UsageResult(raw_id, "rejected", error=str(exc)))
            continue

        customer_id = customers.get(rec.customer)
        if customer_id is None:
            results.append(UsageResult(rec.event_id, "rejected", error=f"unknown customer '{rec.customer}'"))
            continue
        if _utc(rec.occurred_at) > _utc(now) + FUTURE_TOLERANCE:
            results.append(UsageResult(rec.event_id, "rejected", error="occurred_at is in the future"))
            continue

        normalised = rec.model_dump(mode="json")
        normalised["occurred_at"] = _utc(rec.occurred_at).isoformat()
        normalised["costs"] = micros
        normalised["unit"] = unit
        payload_hash = hashlib.sha256(canonical_json(normalised).encode("utf-8")).hexdigest()

        if rec.event_id in known:
            if known[rec.event_id] == payload_hash:
                results.append(UsageResult(rec.event_id, "duplicate"))
            else:
                results.append(UsageResult(rec.event_id, "rejected", error="event_id already recorded with different data"))
            continue

        units = billable_units(unit, rec.quantity)
        if customer_id in weighted:
            units = weighted[customer_id].units(sum(micros.values()), per)
        call = Call(
            tenant_id=tenant_id, end_customer_id=customer_id, call_id=rec.event_id, started_at=_utc(rec.occurred_at),
            duration_seconds=rec.quantity if unit == "minutes" else 0, billable_minutes=units,
            unit=unit, raw_quantity=rec.quantity, costs_json=dict(sorted(micros.items())),
            cost_stt_micros=0, cost_llm_micros=0, cost_tts_micros=0, cost_telephony_micros=0,
            cost_total_micros=sum(micros.values()),
            attributes_json=json.dumps(rec.attributes, sort_keys=True) if rec.attributes else None,
            payload_hash=payload_hash, prev_hash="", row_hash="",
        )
        call.prev_hash, call.row_hash = append_link(db, tenant_id=tenant_id, chain="calls", payload=call_payload(call))
        db.add(call)
        known[rec.event_id] = payload_hash
        first_accepted = True
        results.append(UsageResult(rec.event_id, "accepted", billable_units=units))

    if first_accepted:
        policy = db.get(MarginPolicy, tenant_id)
        if policy is not None and policy.first_call_at is None:
            policy.first_call_at = now
    return results
