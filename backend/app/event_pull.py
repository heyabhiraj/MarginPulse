"""Event pull for self-serve tenants (self-serve spec §3, spike T0 Q6).

A self-serve tenant's Stripe account has no webhook pointing at MarginPulse, so the worker pulls its events with that
tenant's own gateway: every event of `PULLED_EVENT_TYPES` created since a minute before the cursor second, oldest
first, each through `webhooks.process_event(tenant_id=…)`. The cursor ("<created>:<event id>", set when Stripe is
connected) moves past an event only once it is processed, and never moves back.

A failing event stops this tenant's pull: the cursor stays before it, so it is retried first on the next tick and
nothing after it is skipped; other tenants are unaffected. Retries are bounded for permanent errors only: once an event
has failed `settings.event_skip_after_attempts` times over at least `settings.event_skip_after_seconds` (counted in
this worker process), it is skipped — recorded as a "skipped" `BillingEvent` (so a webhook copy is a duplicate) and
audited, in one commit — and the pull goes on. Transient Stripe errors (network, rate limit, 5xx) and database
`OperationalError`s are never skipped: they block until they clear.

Re-listing (the cursor second, and the minute before it for events Stripe makes visible late) is harmless: the
cursor's own event is not redone, and the rest are dropped by the event-id dedupe or re-judged foreign without being
counted again.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app import webhooks
from app.audit import record_audit
from app.config import settings
from app.models import BillingEvent, Tenant
from app.stripe_gateway import PULLED_EVENT_TYPES, StripeGateway, is_transient_stripe_error

log = logging.getLogger(__name__)

SKIPPED = (webhooks.DUPLICATE, webhooks.FOREIGN)
LOOKBACK_SECONDS = 60  # list from a minute before the cursor second: catches events that become visible late

# (tenant id, event id) → (failed attempts, `now` of the first failure). In memory: a restart starts the count again.
_failures: dict[tuple[str, str], tuple[int, int]] = {}


def parse_cursor(value: str | None) -> tuple[int, str | None] | None:
    """`"<created>:<event id>"` → (created, event id or None); None for no cursor or an unreadable one."""
    if not value:
        return None
    created, _, event_id = value.partition(":")
    try:
        return int(created), (event_id or None)
    except ValueError:
        return None


def format_cursor(created: int, event_id: str) -> str:
    return f"{int(created)}:{event_id}"


@dataclass
class PullReport:
    processed: int = 0  # events handled and recorded
    skipped: int = 0  # new events not handled: already processed (duplicate), another intake's (foreign), dead-lettered
    failed_event_id: str | None = None  # the event this pull stopped at; retried first next time


def _never_skipped(exc: Exception) -> bool:
    return is_transient_stripe_error(exc) or isinstance(exc, OperationalError)


def _record_failure(tenant_id: str, event: dict, exc: Exception, now: int) -> bool:
    """Count one failure of the event; True when it is permanent and its retries are used up (skip it)."""
    key = (tenant_id, event["id"])
    attempts, first = _failures.get(key, (0, now))
    attempts += 1
    _failures[key] = (attempts, first)
    limit = settings.event_skip_after_attempts
    if _never_skipped(exc) or attempts < limit or now - first < settings.event_skip_after_seconds:
        if attempts == 1 or attempts % limit == 0:
            log.warning("Event pull for tenant %s stopped at event %s (%s): %s, attempt %d; retried next tick",
                        tenant_id, event["id"], event.get("type"), type(exc).__name__, attempts)
        return False
    return True


def _dead_letter(db: Session, tenant_id: str, event: dict, exc: Exception, *, move_cursor: bool) -> None:
    """Skip a permanently failing event in one commit: a "skipped" BillingEvent (a later copy is a duplicate), an
    audit entry (event id, type, error type, attempts; never the error text) and, when it is past the cursor, the
    cursor moved past it."""
    attempts, _ = _failures[(tenant_id, event["id"])]
    db.add(BillingEvent(stripe_event_id=event["id"], event_type=event.get("type") or "", status="skipped",
                        data_json="{}"))
    record_audit(db, tenant_id=tenant_id, actor="event_pull", actor_kind="system", action="stripe.event_skipped",
                 subject_type="stripe_event", subject_id=event["id"],
                 details={"event_id": event["id"], "type": event.get("type"), "error_type": type(exc).__name__,
                          "attempts": attempts})
    if move_cursor:
        db.get(Tenant, tenant_id).event_cursor = format_cursor(event["created"], event["id"])
    db.commit()
    log.warning("Event pull for tenant %s skipped event %s (%s) after %d failed attempts (%s)",
                tenant_id, event["id"], event.get("type"), attempts, type(exc).__name__)


def pull_tenant_events(db: Session, gateway: StripeGateway, *, tenant_id: str, now: int) -> PullReport:
    """Pull and process one self-serve tenant's new Stripe events with `gateway`, that tenant's own key.

    No (readable) cursor → nothing to do: the tenant hasn't connected Stripe. A failing event is rolled back and
    logged by tenant, event id, type and error type only (never the error text, which may echo request data); it stops
    the pull until it succeeds or, for a permanent error, until its bounded retries are used up and it is skipped.
    """
    report = PullReport()
    tenant = db.get(Tenant, tenant_id)
    cursor = parse_cursor(tenant.event_cursor if tenant is not None else None)
    if cursor is None:
        return report
    since, cursor_event_id = cursor
    events = gateway.list_events_since(created_gte=max(0, since - LOOKBACK_SECONDS), types=PULLED_EVENT_TYPES)
    ids = [event["id"] for event in events]
    start = ids.index(cursor_event_id) + 1 if cursor_event_id in ids else 0  # first event after the cursor's own
    for position, event in enumerate(events):
        if position == start - 1:
            continue  # the cursor's own event: already processed
        # Past the cursor: listed after its event and not before its second. Only such an event moves the cursor
        # (never back) or counts as skipped; an earlier one is a re-listing, processed only if it is new.
        past_cursor = position >= start and event["created"] >= since
        try:
            outcome = webhooks.process_event(db, gateway, event, now=now, tenant_id=tenant_id)
        except Exception as exc:
            db.rollback()
            if not _record_failure(tenant_id, event, exc, now):
                report.failed_event_id = event["id"]
                break
            try:
                _dead_letter(db, tenant_id, event, exc, move_cursor=past_cursor)
            except Exception as dead_letter_exc:  # e.g. a webhook copy recorded meanwhile: next pull sees a duplicate
                db.rollback()
                log.warning("Event pull for tenant %s could not skip event %s (%s): %s", tenant_id, event["id"],
                            event.get("type"), type(dead_letter_exc).__name__)
                report.failed_event_id = event["id"]
                break
            _failures.pop((tenant_id, event["id"]), None)
            report.skipped += 1
            continue
        _failures.pop((tenant_id, event["id"]), None)
        if outcome not in SKIPPED:
            report.processed += 1
        elif past_cursor:
            report.skipped += 1
        if past_cursor:
            db.get(Tenant, tenant_id).event_cursor = format_cursor(event["created"], event["id"])
            db.commit()
    return report
