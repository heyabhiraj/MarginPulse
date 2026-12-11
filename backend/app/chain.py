import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models import AuditEvent, Call, ChainHead

GENESIS = "0" * 64


def canonical_json(data: dict) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _iso(value: datetime) -> str:
    """UTC ISO-8601; naive values (SQLite drops tzinfo) are treated as UTC."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _hash(prev_hash: str, payload: dict) -> str:
    return hashlib.sha256(f"{prev_hash}|{canonical_json(payload)}".encode("utf-8")).hexdigest()


def append_link(db: Session, *, tenant_id: str, chain: Literal["calls", "audit"], payload: dict) -> tuple[str, str]:
    """Extend the tenant's chain head; returns (prev_hash, row_hash). Does not commit.

    Appends to a chain are serialized. On SQLite `with_for_update()` is a no-op and pysqlite only opens a
    transaction at the first write, so a plain SELECT lets two writers read the same head and fork the chain. A
    no-op UPDATE of the head first takes SQLite's write lock (it is held to commit; a second writer waits on the
    busy timeout, even when the head row does not exist yet), then the head is read fresh: `populate_existing`
    because sessions keep objects across commits. PostgreSQL keeps its row lock via FOR UPDATE.
    """
    if chain not in _CHAINS:
        raise ValueError(f"unknown chain: {chain}")
    where = (ChainHead.tenant_id == tenant_id, ChainHead.chain == chain)
    db.execute(update(ChainHead).where(*where).values(length=ChainHead.length)
               .execution_options(synchronize_session=False))
    head = db.execute(
        select(ChainHead).where(*where).with_for_update().execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if head is None:
        head = ChainHead(tenant_id=tenant_id, chain=chain, last_hash=GENESIS, length=0)
        db.add(head)
    prev = head.last_hash
    row_hash = _hash(prev, payload)
    head.last_hash = row_hash
    head.length = (head.length or 0) + 1
    db.flush()
    return prev, row_hash


def call_payload(call: Call) -> dict:
    payload = {
        "call_id": call.call_id,
        "end_customer_id": call.end_customer_id,
        "started_at": _iso(call.started_at),
        "duration_seconds": call.duration_seconds,
        "billable_minutes": call.billable_minutes,
        "cost_stt_micros": call.cost_stt_micros,
        "cost_llm_micros": call.cost_llm_micros,
        "cost_tts_micros": call.cost_tts_micros,
        "cost_telephony_micros": call.cost_telephony_micros,
        "cost_total_micros": call.cost_total_micros,  # R1's cost basis sums this column
        "payload_hash": call.payload_hash,
    }
    if call.costs_json is not None:  # usage-endpoint rows only; voice rows hash exactly as before
        payload["unit"] = call.unit
        payload["raw_quantity"] = call.raw_quantity
        payload["costs_json"] = dict(sorted(call.costs_json.items()))
    return payload


def audit_payload(event: AuditEvent) -> dict:
    return {
        "actor": event.actor,
        "actor_kind": event.actor_kind,
        "action": event.action,
        "subject_type": event.subject_type,
        "subject_id": event.subject_id,
        "details_json": event.details_json,
        "created_at": _iso(event.created_at),
    }


_CHAINS = {"calls": (Call, call_payload), "audit": (AuditEvent, audit_payload)}


@dataclass
class ChainReport:
    ok: bool
    length: int
    broken_at_id: int | None
    reason: str | None = None


def verify_chain(db: Session, *, tenant_id: str, chain: str) -> ChainReport:
    """Walk rows in insertion (id) order, checking linkage and recomputing each row_hash."""
    if chain not in _CHAINS:
        raise ValueError(f"unknown chain: {chain}")
    model, payload_fn = _CHAINS[chain]
    rows = list(db.execute(select(model).where(model.tenant_id == tenant_id).order_by(model.id)).scalars())
    expected = GENESIS
    for row in rows:
        if row.prev_hash != expected or _hash(row.prev_hash, payload_fn(row)) != row.row_hash:
            return ChainReport(ok=False, length=len(rows), broken_at_id=row.id,
                               reason=f"record {row.id} does not match the chain")
        expected = row.row_hash
    head = db.get(ChainHead, (tenant_id, chain))
    if head is None:
        if rows:
            return ChainReport(ok=False, length=len(rows), broken_at_id=None,
                               reason=f"chain has {len(rows)} records but no recorded head")
    elif head.length != len(rows) or head.last_hash != expected:
        return ChainReport(ok=False, length=len(rows), broken_at_id=None,
                           reason=f"chain has {len(rows)} of {head.length} recorded records")
    return ChainReport(ok=True, length=len(rows), broken_at_id=None)
