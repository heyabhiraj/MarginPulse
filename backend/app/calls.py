"""Call ingestion: validate, dedupe, hash-chain and store vendor call records."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.chain import append_link, call_payload, canonical_json
from app.models import Call, EndCustomer, MarginPolicy
from app.money import billable_minutes, parse_usd_to_micros
from app.ratecard import resolve_llm_usage
from app.weighting import weightings

COMPONENTS = ("stt", "llm", "tts", "telephony")
FUTURE_TOLERANCE = timedelta(minutes=5)
MAX_ATTRIBUTES_BYTES = 2048


class CallRecord(BaseModel):
    call_id: str = Field(min_length=1, max_length=100)
    customer: str = Field(min_length=1, max_length=100)
    started_at: datetime
    duration_seconds: int = Field(ge=0, le=86_400)
    costs: dict[Literal["stt", "llm", "tts", "telephony"], str | int | float]
    attributes: dict = Field(default_factory=dict)

    @field_validator("started_at")
    @classmethod
    def _tz_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("started_at must include a timezone")
        return value

    @field_validator("costs")
    @classmethod
    def _all_costs(cls, value: dict) -> dict:
        missing = [c for c in COMPONENTS if c not in value]
        if missing:
            raise ValueError(f"costs must include {', '.join(missing)}")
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
class CallResult:
    call_id: str
    status: Literal["accepted", "duplicate", "rejected"]
    billable_minutes: int | None = None
    error: str | None = None


def _validation_message(exc: ValidationError) -> str:
    err = exc.errors()[0]
    msg = str(err["msg"])
    if msg.startswith("Value error, "):
        msg = msg[len("Value error, "):]
    loc = ".".join(str(part) for part in err["loc"])
    if not loc or msg.startswith(loc):
        return msg
    return f"{loc}: {msg}"


def _utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc)


def ingest_calls(db: Session, *, tenant_id: str, records: list[dict], now: datetime) -> list[CallResult]:
    customers = {c.external_ref: c.id for c in db.scalars(select(EndCustomer).where(EndCustomer.tenant_id == tenant_id))}
    weighted = weightings(db, tenant_id)
    wanted = [r["call_id"] for r in records if isinstance(r, dict) and isinstance(r.get("call_id"), str)]
    known: dict[str, str] = {}
    if wanted:
        for call_id, payload_hash in db.execute(
            select(Call.call_id, Call.payload_hash).where(Call.tenant_id == tenant_id, Call.call_id.in_(wanted))
        ):
            known[call_id] = payload_hash

    results: list[CallResult] = []
    first_accepted = False
    for raw in records:
        raw_id = str(raw.get("call_id", "")) if isinstance(raw, dict) else ""
        try:
            raw = resolve_llm_usage(db, tenant_id, raw)
            rec = CallRecord.model_validate(raw)
            micros = {}
            for component in COMPONENTS:
                try:
                    micros[component] = parse_usd_to_micros(rec.costs[component])
                except ValueError as exc:
                    raise ValueError(f"costs.{component}: {exc}") from exc
        except ValidationError as exc:
            results.append(CallResult(raw_id, "rejected", error=_validation_message(exc)))
            continue
        except ValueError as exc:
            results.append(CallResult(raw_id, "rejected", error=str(exc)))
            continue

        customer_id = customers.get(rec.customer)
        if customer_id is None:
            results.append(CallResult(rec.call_id, "rejected", error=f"unknown customer '{rec.customer}'"))
            continue
        if _utc(rec.started_at) > _utc(now) + FUTURE_TOLERANCE:
            results.append(CallResult(rec.call_id, "rejected", error="started_at is in the future"))
            continue

        normalised = rec.model_dump(mode="json")
        normalised["started_at"] = _utc(rec.started_at).isoformat()
        normalised["costs"] = micros
        payload_hash = hashlib.sha256(canonical_json(normalised).encode("utf-8")).hexdigest()

        if rec.call_id in known:
            if known[rec.call_id] == payload_hash:
                results.append(CallResult(rec.call_id, "duplicate"))
            else:
                results.append(CallResult(rec.call_id, "rejected", error="call_id already recorded with different data"))
            continue

        minutes = billable_minutes(rec.duration_seconds)
        if customer_id in weighted:
            minutes = weighted[customer_id].units(sum(micros.values()))
        call = Call(
            tenant_id=tenant_id, end_customer_id=customer_id, call_id=rec.call_id, started_at=_utc(rec.started_at),
            duration_seconds=rec.duration_seconds, billable_minutes=minutes,
            unit="minutes", raw_quantity=rec.duration_seconds,
            cost_stt_micros=micros["stt"], cost_llm_micros=micros["llm"], cost_tts_micros=micros["tts"],
            cost_telephony_micros=micros["telephony"], cost_total_micros=sum(micros.values()),
            attributes_json=json.dumps(rec.attributes, sort_keys=True) if rec.attributes else None,
            payload_hash=payload_hash, prev_hash="", row_hash="",
        )
        call.prev_hash, call.row_hash = append_link(db, tenant_id=tenant_id, chain="calls", payload=call_payload(call))
        db.add(call)
        known[rec.call_id] = payload_hash
        first_accepted = True
        results.append(CallResult(rec.call_id, "accepted", billable_minutes=minutes))

    if first_accepted:
        policy = db.get(MarginPolicy, tenant_id)
        if policy is not None and policy.first_call_at is None:
            policy.first_call_at = now
    return results
