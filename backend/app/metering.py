"""Exactly-once delivery of billable usage to Stripe.

`claim_batches` groups unbatched calls into one `MeterBatch` per end customer and commits the batch together with
its calls' `meter_batch_id` before anything is sent (write-ahead). `send_due_batches` then sends each batch as one
meter event with identifier `mpb_{batch.id}` and keeps resending the same identifier until Stripe acknowledges it.
Stripe rejects a repeated identifier, which means an earlier send already landed: that counts as sent (ruling
R-26). Failures back off `min(2**attempts, 300)` s; the 8th failure dead-letters the batch and audits it. A key
Stripe rejects (revoked, or missing a permission) is not the batch's fault: it consumes no attempt, the batch stays
due, the rest of that gateway's sends wait for the next tick and the outage is logged once (exception type only).

Every step takes an optional `tenant_id`: the worker runs one tenant at a time on that tenant's own gateway and meter
event name (self-serve spec §3), so a tenant's calls, clocks and batches never reach another tenant's Stripe key.
Without it (legacy single-gateway callers) every tenant's rows are handled, as before.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.config import settings
from app.models import Call, EndCustomer, MeterBatch
from app.stripe_gateway import DuplicateMeterEvent, StripeGateway, is_key_rejected

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 8
MAX_BACKOFF_SECONDS = 300
MAX_ERROR_CHARS = 1_000
BOOKKEEPING_RETRY_SECONDS = 30  # delay after our own DB/audit failure (not a Stripe failure)
CLAIM_LIMIT = 50_000  # calls per claim; any remainder is claimed on the next tick
_ID_CHUNK = 500  # call ids per UPDATE … WHERE id IN (…)
KEY_REJECTED = "Stripe rejected the API key; reconnect Stripe. The batch is retried and keeps its attempts."
_key_rejected_logged: set[str | None] = set()  # tenant ids (None: legacy all-tenant runs) logged this outage


@dataclass
class SendReport:
    sent: int = 0
    failed: int = 0  # failed and scheduled for a retry
    dead: int = 0  # failed for the last time

    def __add__(self, other: SendReport) -> SendReport:
        return SendReport(self.sent + other.sent, self.failed + other.failed, self.dead + other.dead)


def _unclaimed_calls(tenant_id: str | None = None):
    where = (Call.meter_batch_id.is_(None), Call.billable_minutes > 0,
             EndCustomer.stripe_customer_id.is_not(None), EndCustomer.stripe_customer_id != "")
    if tenant_id is None:
        return where
    return (*where, Call.tenant_id == tenant_id, EndCustomer.tenant_id == tenant_id)


def resolve_clock_times(db: Session, gateway: StripeGateway, *, tenant_id: str | None = None) -> dict[str, int]:
    """Read each distinct test clock's frozen time, before any row lock is taken (ruling R-51).

    Only clocks of customers with unclaimed billable calls are read, once each. A clock whose lookup fails is logged
    (clock id and exception type only) and left out of the map: `claim_batches` then leaves that clock's customers
    unclaimed for this tick and still claims everyone else. With `tenant_id`, only that tenant's clocks are read.
    """
    clocks = db.execute(
        select(EndCustomer.stripe_clock_id, func.min(EndCustomer.stripe_customer_id))
        .join(Call, Call.end_customer_id == EndCustomer.id)
        .where(*_unclaimed_calls(tenant_id), EndCustomer.stripe_clock_id.is_not(None),
               EndCustomer.stripe_clock_id != "")
        .group_by(EndCustomer.stripe_clock_id).order_by(EndCustomer.stripe_clock_id)).all()
    db.rollback()  # end the read transaction: no Stripe call happens while a transaction is open
    times: dict[str, int] = {}
    for clock_id, stripe_customer_id in clocks:
        try:
            times[clock_id] = int(gateway.customer_now(stripe_customer_id))
        except Exception as exc:
            if is_key_rejected(exc):  # every other lookup on this key fails the same way
                _log_key_rejected(tenant_id, exc)
                break
            log.warning("Test clock %s: time lookup failed (%s); its customers are skipped this tick",
                        clock_id, type(exc).__name__)
    return times


def _log_key_rejected(tenant_id: str | None, exc: Exception) -> None:
    if tenant_id not in _key_rejected_logged:
        _key_rejected_logged.add(tenant_id)
        log.warning("Stripe rejected the key of tenant %s (%s): meter delivery waits, no attempt is consumed, until "
                    "Stripe is reconnected", tenant_id or "(all)", type(exc).__name__)


def claim_batches(db: Session, *, now: int, limit: int = CLAIM_LIMIT, clock_times: dict[str, int] | None = None,
                  tenant_id: str | None = None) -> list[MeterBatch]:
    """Batch every unbatched call with billable units (only `tenant_id`'s when given), one batch per end customer;
    commits.

    A customer on a Stripe test clock lives in clock time: Stripe rejects its meter event when stamped later than
    the clock's frozen time + 300 s and bills it by that time. With `clock_times` (from `resolve_clock_times`,
    read outside this transaction) its batch is stamped `clock_times[clock_id]`; customers whose clock is missing
    from the map are skipped and stay unclaimed. Everyone else gets `now`. Without `clock_times` (or with an empty map) clocked customers are skipped.

    `FOR UPDATE OF calls SKIP LOCKED` (PostgreSQL; ignored by SQLite) keeps concurrent workers from claiming the
    same calls.
    """
    clock_times = clock_times or {}  # never wall-stamp a clocked customer: without its clock time it is skipped
    where = [*_unclaimed_calls(tenant_id),
             or_(EndCustomer.stripe_clock_id.is_(None), EndCustomer.stripe_clock_id == "",
                 EndCustomer.stripe_clock_id.in_(list(clock_times)))]
    rows = db.execute(
        select(Call.id, Call.tenant_id, Call.end_customer_id, Call.billable_minutes, EndCustomer.stripe_customer_id,
               EndCustomer.stripe_clock_id)
        .join(EndCustomer, EndCustomer.id == Call.end_customer_id)
        .where(*where)
        .order_by(Call.id).limit(limit)
        .with_for_update(of=Call, skip_locked=True)).all()

    groups: dict[str, tuple[MeterBatch, list[int]]] = {}
    for call_id, tenant_id, end_customer_id, minutes, stripe_customer_id, clock_id in rows:
        if end_customer_id not in groups:
            stamp = now
            if clock_id:
                stamp = clock_times[clock_id]
            batch_id = str(uuid.uuid4())
            groups[end_customer_id] = (MeterBatch(
                id=batch_id, identifier=f"mpb_{batch_id}", tenant_id=tenant_id, end_customer_id=end_customer_id,
                stripe_customer_id=stripe_customer_id, value=0, meter_timestamp=stamp, status="pending",
                attempts=0, next_attempt_at=now), [])
        batch, call_ids = groups[end_customer_id]
        batch.value += int(minutes)
        call_ids.append(call_id)

    db.add_all(batch for batch, _ in groups.values())
    db.flush()
    for batch, call_ids in groups.values():
        for i in range(0, len(call_ids), _ID_CHUNK):
            db.execute(update(Call).where(Call.id.in_(call_ids[i:i + _ID_CHUNK])).values(meter_batch_id=batch.id))
    db.commit()
    return [batch for batch, _ in groups.values()]


def send_due_batches(db: Session, gateway: StripeGateway, *, event_name: str, now: int,
                     tenant_id: str | None = None) -> SendReport:
    """Send every `pending` batch (only `tenant_id`'s when given) whose `next_attempt_at <= now`, one locked row and
    one commit per batch.

    A batch whose own bookkeeping raises (audit insert, commit) is rolled back, logged and deferred; the remaining
    batches are still sent in the same call.
    """
    where = [MeterBatch.status == "pending", MeterBatch.next_attempt_at <= now]
    if tenant_id is not None:
        where.append(MeterBatch.tenant_id == tenant_id)
    due = db.scalars(select(MeterBatch.id).where(*where).order_by(MeterBatch.next_attempt_at, MeterBatch.id)).all()
    report = SendReport()
    for batch_id in due:
        try:
            outcome = _send_one(db, gateway, batch_id, event_name=event_name, now=now)
        except Exception as exc:  # bookkeeping (lock, audit, commit) failed: isolate it so later batches still go
            db.rollback()
            log.exception("Meter batch %s: bookkeeping failed; it stays pending and is retried", batch_id)
            _defer(db, batch_id, exc, now=now)
            outcome = "failed"
        if outcome == "rejected":  # the key itself was refused: every other batch on it would fail the same way
            report.failed += 1
            break
        if outcome is not None:
            setattr(report, outcome, getattr(report, outcome) + 1)
    return report


def _send_one(db: Session, gateway: StripeGateway, batch_id: str, *, event_name: str, now: int) -> str | None:
    """Lock one due batch, send it, record the outcome and commit. None when another worker has it."""
    batch = db.scalars(
        select(MeterBatch).where(MeterBatch.id == batch_id, MeterBatch.status == "pending",
                                 MeterBatch.next_attempt_at <= now)
        .with_for_update(skip_locked=True).execution_options(populate_existing=True)).first()
    if batch is None:  # another worker holds or already finished it
        db.rollback()
        return None
    outcome = _send(db, gateway, batch, event_name=event_name, now=now)
    db.commit()
    return outcome


def _defer(db: Session, batch_id: str, exc: Exception, *, now: int) -> None:
    """Best effort after a rolled-back bookkeeping failure: retry this batch in 30 s instead of every tick.

    Attempts are left untouched; if the event did reach Stripe, the retry resolves as a duplicate (sent).
    """
    try:
        db.execute(update(MeterBatch).where(MeterBatch.id == batch_id, MeterBatch.status == "pending")
                   .values(next_attempt_at=now + BOOKKEEPING_RETRY_SECONDS,
                           last_error=f"bookkeeping: {type(exc).__name__}: {exc}"[:MAX_ERROR_CHARS])
                   .execution_options(synchronize_session=False))
        db.commit()
    except Exception:
        db.rollback()
        log.exception("Meter batch %s: could not defer after a bookkeeping failure", batch_id)


def _send(db: Session, gateway: StripeGateway, batch: MeterBatch, *, event_name: str, now: int) -> str:
    try:
        gateway.send_meter_event(event_name=event_name, stripe_customer_id=batch.stripe_customer_id,
                                 value=int(batch.value), identifier=batch.identifier,
                                 timestamp=batch.meter_timestamp)
    except DuplicateMeterEvent:
        log.info("Meter batch %s was already delivered (duplicate identifier)", batch.identifier)
    except Exception as exc:
        if is_key_rejected(exc):  # not the batch's fault: keep its attempts, leave it due, never store Stripe's text
            batch.last_error = f"{type(exc).__name__}: {KEY_REJECTED}"
            _log_key_rejected(batch.tenant_id, exc)
            return "rejected"
        return _failed(db, batch, exc, now=now)
    _key_rejected_logged.discard(batch.tenant_id)
    batch.status = "sent"
    batch.sent_at = datetime.now(timezone.utc)
    batch.last_error = None
    return "sent"


def _failed(db: Session, batch: MeterBatch, exc: Exception, *, now: int) -> str:
    batch.attempts += 1
    batch.last_error = f"{type(exc).__name__}: {exc}"[:MAX_ERROR_CHARS]
    if batch.attempts >= MAX_ATTEMPTS:
        batch.status = "dead"
        record_audit(db, tenant_id=batch.tenant_id, actor="system", actor_kind="system", action="meter.batch_dead",
                     subject_type="meter_batch", subject_id=batch.id, details={
                         "identifier": batch.identifier, "end_customer_id": batch.end_customer_id,
                         "value": int(batch.value), "attempts": batch.attempts, "last_error": batch.last_error})
        log.error("Meter batch %s dead-lettered after %d attempts: %s", batch.identifier, batch.attempts,
                  batch.last_error)
        return "dead"
    batch.next_attempt_at = now + min(2 ** batch.attempts, MAX_BACKOFF_SECONDS)
    log.warning("Meter batch %s attempt %d failed: %s", batch.identifier, batch.attempts, batch.last_error)
    return "failed"


def run_metering_tick(db: Session, gateway: StripeGateway, *, now: int, tenant_id: str | None = None,
                      event_name: str | None = None) -> SendReport:
    """Retry due batches first (a crash may have left claimed, unsent ones), then claim new calls and send them.

    With `tenant_id`, only that tenant's batches and calls, on `gateway` (that tenant's own) and `event_name` (its
    meter; None means the seeded voice meter).
    """
    event_name = event_name or settings.voice_meter_event_name
    report = send_due_batches(db, gateway, event_name=event_name, now=now, tenant_id=tenant_id)
    claim_batches(db, now=now, clock_times=resolve_clock_times(db, gateway, tenant_id=tenant_id), tenant_id=tenant_id)
    return report + send_due_batches(db, gateway, event_name=event_name, now=now, tenant_id=tenant_id)
