"""Event pull for self-serve tenants (self-serve spec §3, spike T0 Q6).

A self-serve tenant's Stripe account has no webhook pointing at MarginPulse, so the worker pulls its events with that
tenant's own gateway: every event of `PULLED_EVENT_TYPES` created at or after the cursor second, oldest first, each
through `webhooks.process_event(tenant_id=…)`. The cursor ("<created>:<event id>", set when Stripe is connected) moves
past an event only once it is processed. A failing event stops this tenant's pull: the cursor stays before it, so it
is retried first on the next tick and nothing after it is skipped; other tenants are unaffected.

Events of the cursor second are listed again on the next pull (several events can share a second): the cursor's own
event is not redone and the rest are dropped by the event-id dedupe (`BillingEvent`) or re-judged foreign.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app import webhooks
from app.models import Tenant
from app.stripe_gateway import PULLED_EVENT_TYPES, StripeGateway

log = logging.getLogger(__name__)

SKIPPED = (webhooks.DUPLICATE, webhooks.FOREIGN)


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
    skipped: int = 0  # already processed (duplicate) or another intake's (foreign)
    failed_event_id: str | None = None  # the event this pull stopped at; retried first next time


def pull_tenant_events(db: Session, gateway: StripeGateway, *, tenant_id: str, now: int) -> PullReport:
    """Pull and process one self-serve tenant's new Stripe events with `gateway`, that tenant's own key.

    No (readable) cursor → nothing to do: the tenant hasn't connected Stripe. A failing event is rolled back and
    logged by tenant, event id and type only (never the error text, which may echo request data), and stops the pull.
    """
    report = PullReport()
    tenant = db.get(Tenant, tenant_id)
    cursor = parse_cursor(tenant.event_cursor if tenant is not None else None)
    if cursor is None:
        return report
    since, cursor_event_id = cursor
    events = gateway.list_events_since(created_gte=since, types=PULLED_EVENT_TYPES)
    ids = [event["id"] for event in events]
    start = ids.index(cursor_event_id) + 1 if cursor_event_id in ids else 0  # first event after the cursor's own
    for position, event in enumerate(events):
        if position == start - 1:
            continue  # the cursor's own event: already processed
        try:
            outcome = webhooks.process_event(db, gateway, event, now=now, tenant_id=tenant_id)
        except Exception as exc:
            db.rollback()
            log.warning("Event pull for tenant %s stopped at event %s (%s): %s; retried next tick",
                        tenant_id, event["id"], event.get("type"), type(exc).__name__)
            report.failed_event_id = event["id"]
            break
        if outcome in SKIPPED:
            report.skipped += 1
        else:
            report.processed += 1
        if position >= start:  # an event of the cursor second listed before the cursor never moves it back
            db.get(Tenant, tenant_id).event_cursor = format_cursor(event["created"], event["id"])
            db.commit()
    return report
