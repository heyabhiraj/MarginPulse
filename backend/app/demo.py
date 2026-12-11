"""Demo console: month simulator, Stripe sync check, duplicate injection, test-clock advance."""

from __future__ import annotations

import json
import random
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Callable

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.calls import ingest_calls
from app.models import AuditEvent, Call, EndCustomer, MarginPolicy, MeterBatch, Tenant
from app.money import billable_minutes
from app.reconcile import _cancelled as reconcile_cancelled, offer
from app.stripe_gateway import StripeGateway
from app.units import meter_event_name

CHUNK = 500
WINDOW_SECONDS = 600


@dataclass(frozen=True)
class Profile:
    external_ref: str
    target_minutes: int
    avg_call_minutes: int
    cost_micros_per_min: dict[str, int]


DEMO_PROFILES: dict[str, Profile] = {
    "cc_bluefin": Profile("cc_bluefin", 40_120, 11,
                          {"stt": 10_000, "llm": 55_000, "tts": 45_000, "telephony": 15_000}),
    "cc_lantern": Profile("cc_lantern", 60_050, 3,
                          {"stt": 7_000, "llm": 12_000, "tts": 15_000, "telephony": 11_000}),
    "cc_northwind": Profile("cc_northwind", 18_010, 5,
                            {"stt": 8_000, "llm": 20_000, "tts": 15_000, "telephony": 12_000}),
}


@dataclass
class DemoProgress:
    running: bool = False
    calls_done: int = 0
    calls_total: int = 0
    error: str | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def try_start(self) -> bool:
        with self._lock:
            if self.running:
                return False
            self.running, self.calls_done, self.calls_total, self.error = True, 0, 0, None
            return True

    def update(self, **values) -> None:
        with self._lock:
            for key, value in values.items():
                setattr(self, key, value)

    def add_done(self, n: int) -> None:
        with self._lock:
            self.calls_done += n

    def snapshot(self) -> dict:
        with self._lock:
            return {"running": self.running, "calls_done": self.calls_done,
                    "calls_total": self.calls_total, "error": self.error}


def _usd(micros: int) -> str:
    return format(Decimal(micros).scaleb(-6), "f")


def generate_calls(profile: Profile, *, seed: int, start: datetime, now: datetime | None = None) -> list[dict]:
    """Deterministic calls in [start, start + 600 s); with `now`, offsets are clamped so none is later than now."""
    cap = WINDOW_SECONDS if now is None else max(0, int((now - start).total_seconds()) - 1)
    rng = random.Random(seed)
    avg = profile.avg_call_minutes
    n = max(1, round(profile.target_minutes / avg))
    minutes: list[int] = []
    remaining = profile.target_minutes
    for i in range(n - 1):
        slots_after = n - 1 - i  # calls still to come after this one, each needs >= 1 minute
        m = max(1, round(avg * rng.uniform(0.6, 1.4)))
        m = max(1, min(m, remaining - slots_after - 1))
        minutes.append(m)
        remaining -= m
    minutes.append(max(remaining, 1))
    calls = []
    for i, m in enumerate(minutes):
        seconds = rng.randint(max(10, (m - 1) * 60 + 1), m * 60)
        assert billable_minutes(seconds) == m
        offset = min(rng.randrange(WINDOW_SECONDS), cap)
        calls.append({
            "call_id": f"{profile.external_ref}-{seed}-{i:06d}",
            "customer": profile.external_ref,
            "started_at": (start + timedelta(seconds=offset)).isoformat(),
            "duration_seconds": seconds,
            "costs": {c: _usd(m * per_min) for c, per_min in profile.cost_micros_per_min.items()},
        })
    return calls


def _demo_customers(db: Session, tenant_id: str) -> list[EndCustomer]:
    rows = db.scalars(select(EndCustomer).where(
        EndCustomer.tenant_id == tenant_id, EndCustomer.external_ref.in_(list(DEMO_PROFILES))
    ).order_by(EndCustomer.external_ref)).all()
    return list(rows)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def simulate_month(db_factory: Callable[[], Session], *, tenant_id: str, seed: int = 42,
                   duration_seconds: float = 15.0, progress: DemoProgress,
                   profiles: dict[str, Profile] | None = None,
                   now_fn: Callable[[], datetime] = _utc_now) -> None:
    profiles = profiles or DEMO_PROFILES
    try:
        with db_factory() as db:
            now = now_fn()
            streams: list[list[list[dict]]] = []
            for ec in _demo_customers(db, tenant_id):
                profile = profiles.get(ec.external_ref)
                if profile is None:
                    continue
                start = datetime.fromtimestamp(ec.period_start, timezone.utc)
                if now <= start:
                    progress.update(error=f"Billing period for {ec.external_ref} hasn't started yet")
                    continue
                calls = generate_calls(profile, seed=seed, start=start, now=now)
                streams.append([calls[i:i + CHUNK] for i in range(0, len(calls), CHUNK)])
            chunks = [c for group in zip_longest_chunks(streams) for c in group]
            progress.update(calls_total=sum(len(c) for c in chunks))
            pause = duration_seconds / len(chunks) if chunks else 0.0
            for chunk in chunks:
                ingest_calls(db, tenant_id=tenant_id, records=chunk, now=now_fn())
                db.commit()
                progress.add_done(len(chunk))
                if pause:
                    time.sleep(pause)
    except Exception as exc:  # noqa: BLE001 - surfaced to the console, never raised in the thread
        progress.update(error=f"{type(exc).__name__}: {exc}")
    finally:
        progress.update(running=False)


def zip_longest_chunks(streams: list[list[list[dict]]]) -> list[list[list[dict]]]:
    """Round-robin: the i-th chunk of every customer, for i = 0..max."""
    depth = max((len(s) for s in streams), default=0)
    return [[s[i] for s in streams if i < len(s)] for i in range(depth)]


def _cancel_offer(db: Session, gateway: StripeGateway, ec: EndCustomer) -> dict:
    o = offer(db, gateway, ec)
    return {"cancellable": o["cancellable"], "cancel_allowed": o["cancel_allowed"], "reason": o["reason"]}


def stripe_sync(db: Session, gateway: StripeGateway, *, tenant_id: str, now: int) -> list[dict]:
    policy = db.get(MarginPolicy, tenant_id)
    meter_id = policy.stripe_meter_id if policy else None
    cancelled = reconcile_cancelled(db, tenant_id)
    injected_events: dict[str, list[tuple[int, int]]] = {}
    for ev in db.scalars(select(AuditEvent).where(AuditEvent.tenant_id == tenant_id,
                                                  AuditEvent.action == "demo.injected_duplicate",
                                                  AuditEvent.subject_type == "end_customer")):
        try:
            details = json.loads(ev.details_json)
        except (TypeError, ValueError):
            continue  # a malformed audit row must not break the sync
        if not isinstance(details, dict):
            continue
        if details.get("identifier") in cancelled:
            continue  # withdrawn at the source: Stripe no longer counts it
        if isinstance(details.get("timestamp"), int) and isinstance(details.get("minutes"), int):
            injected_events.setdefault(ev.subject_id, []).append((details["timestamp"], details["minutes"]))
    out = []
    for ec in _demo_customers(db, tenant_id):
        ledger = int(db.scalar(select(func.coalesce(func.sum(MeterBatch.value), 0)).where(
            MeterBatch.end_customer_id == ec.id, MeterBatch.status == "sent")) or 0)
        pending = int(db.scalar(
            select(func.coalesce(func.sum(Call.billable_minutes), 0))
            .select_from(Call).outerjoin(MeterBatch, Call.meter_batch_id == MeterBatch.id)
            .where(Call.end_customer_id == ec.id, (MeterBatch.id.is_(None)) | (MeterBatch.status != "sent"))) or 0)
        stripe = gateway.meter_event_total(meter_id=meter_id, stripe_customer_id=ec.stripe_customer_id,
                                           start=ec.period_start, end=now + 300)
        # Same minute alignment as the live meter_event_total window (floor start, ceil end).
        win_start = ec.period_start - ec.period_start % 60
        win_end = now + 300 + (-(now + 300) % 60)
        injected = sum(m for ts, m in injected_events.get(ec.id, []) if win_start <= ts < win_end)
        out.append({"end_customer_id": ec.id, "external_ref": ec.external_ref, "name": ec.name,
                    "ledger_minutes": ledger, "stripe_minutes": stripe, "pending_minutes": pending,
                    "injected_minutes": injected,
                    "ok": stripe == ledger + injected and pending == 0, **_cancel_offer(db, gateway, ec)})
    return out


def inject_duplicate(db: Session, gateway: StripeGateway, *, tenant_id: str, end_customer_id: str,
                     minutes: int = 20, actor: str = "demo-console", now: int | None = None) -> str:
    ec = db.get(EndCustomer, end_customer_id)
    if ec is None or ec.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="End customer not found")
    identifier = f"mp-inject-{uuid.uuid4().hex}"
    # A test-clock customer's meter events must carry clock time (Stripe rejects anything past the clock + 300 s).
    timestamp = (gateway.customer_now(ec.stripe_customer_id) if ec.stripe_clock_id
                 else int(time.time()) if now is None else now)
    gateway.send_meter_event(event_name=meter_event_name(db.get(Tenant, tenant_id)),
                             stripe_customer_id=ec.stripe_customer_id, value=minutes, identifier=identifier,
                             timestamp=timestamp)
    record_audit(db, tenant_id=tenant_id, actor=actor, actor_kind="user", action="demo.injected_duplicate",
                 subject_type="end_customer", subject_id=ec.id, details={"minutes": minutes, "identifier": identifier,
                                                           "timestamp": timestamp})
    db.commit()
    return identifier


def advance_clock(db: Session, gateway: StripeGateway, *, tenant_id: str, now: int,
                  actor: str = "demo-console") -> int:
    clocked = [ec for ec in db.scalars(select(EndCustomer).where(EndCustomer.tenant_id == tenant_id)) if ec.stripe_clock_id]
    if not clocked:
        raise HTTPException(status_code=409, detail="No Stripe test clock to advance")
    target = max(ec.period_end for ec in clocked) + 600
    for clock_id in sorted({ec.stripe_clock_id for ec in clocked}):
        gateway.advance_clock(clock_id=clock_id, to=target)
    record_audit(db, tenant_id=tenant_id, actor=actor, actor_kind="user", action="demo.clock_advanced",
                 subject_type="tenant", subject_id=tenant_id, details={"advanced_to": target, "requested_at": now})
    db.commit()
    return target
