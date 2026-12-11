"""Background worker process: `python -m app.worker` (docker compose service `worker`).

Every `settings.worker_interval_seconds` (`tick_all`), for each tenant, on that tenant's own Stripe gateway only
(self-serve spec §3: a stored key → its own gateway; seeded → the platform key; a self-serve tenant without a
usable key is skipped, so its usage stays unclaimed and nothing falls back to the platform key):
0. every `settings.event_pull_seconds`, for a self-serve tenant only: pull its Stripe events
   (`event_pull.pull_tenant_events`; seeded tenants receive theirs through the platform webhook);
1. meter delivery of that tenant's usage to its meter event name (`metering.run_metering_tick`);
2. every `settings.verification_recheck_seconds`: that tenant's `verification.recheck_waiting`, then re-drive its
   invoices MarginPulse already decided to charge (`verified`/`released`) that are still unpaid — after a failed
   finalize (`last_error`, ruling R-18) or idle for more than 120 s (crash after the write-ahead commit, ruling R-22).
Then, once per tick:
3. the legacy usage outbox (`billing.flush_meter_outbox`): MarginPulse's own platform billing of API analyses, sent
   on the platform key to the platform's own meter; it never touches a tenant's usage ledger.

Each step runs in its own session and its failure is logged without stopping the others or any other tenant.
"""

from __future__ import annotations

import logging
import signal
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import billing, verification
from app.config import settings
from app.database import SessionLocal
from app.event_pull import pull_tenant_events
from app.gateways import Unavailable, resolve_gateway
from app.metering import run_metering_tick
from app.models import Call, InvoiceVerification, MeterBatch, Tenant
from app.stripe_gateway import StripeGateway
from app.units import meter_event_name

log = logging.getLogger("app.worker")

REDRIVE_IDLE_SECONDS = 120
CHARGE_DECIDED = ("verified", "released")
OPEN_VERIFICATIONS = ("waiting", "verifying", *CHARGE_DECIDED)  # statuses a worker step may still act on

Resolve = Callable[[Session, str], StripeGateway | Unavailable | None]
_skip_logged: set[str] = set()  # tenants this process has already logged as skipped (no usable Stripe key)


def _ts(value: datetime) -> int:
    if value.tzinfo is None:  # SQLite drops tzinfo; stored values are UTC
        value = value.replace(tzinfo=timezone.utc)
    return int(value.timestamp())


def redrive_due(db: Session, *, now: int, tenant_id: str | None = None) -> list[str]:
    """Decided-but-unpaid invoices (only `tenant_id`'s when given) whose charge failed or stalled."""
    where = [InvoiceVerification.status.in_(CHARGE_DECIDED)]
    if tenant_id is not None:
        where.append(InvoiceVerification.tenant_id == tenant_id)
    rows = db.scalars(select(InvoiceVerification).where(*where)).all()
    return [r.stripe_invoice_id for r in rows
            if (r.diff_json or {}).get("last_error") or now - _ts(r.updated_at) > REDRIVE_IDLE_SECONDS]


def redrive_charges(db: Session, gateway: StripeGateway, invoice_ids: list[str], *, now: int) -> int:
    """Re-run R4 (which retries finalize + pay) per invoice; one failure never stops the others."""
    done = 0
    for invoice_id in invoice_ids:
        try:
            verification.verify_invoice(db, gateway, invoice_id=invoice_id, now=now)
        except Exception:
            db.rollback()
            log.exception("Re-driving the charge for invoice %s failed", invoice_id)
            continue
        done += 1
    return done


def _step(db_factory: Callable[[], Session], name: str, fn: Callable[[Session], Any], default: Any) -> Any:
    try:
        with db_factory() as db:
            return fn(db)
    except Exception:
        log.exception("Worker step %s failed", name)
        return default


def _worker_tenant_ids(db: Session) -> list[str]:
    """Every tenant row, plus any tenant id that has worker work (unclaimed calls, pending batches, open invoice
    verifications) but no row: those resolve like any id without a row (platform key, `voice_minutes`), so nothing
    that was metered before tenant rows existed silently stops being metered."""
    ids = set(db.scalars(select(Tenant.id)))
    ids.update(db.scalars(select(Call.tenant_id).where(Call.meter_batch_id.is_(None)).distinct()))
    ids.update(db.scalars(select(MeterBatch.tenant_id).where(MeterBatch.status == "pending").distinct()))
    ids.update(db.scalars(select(InvoiceVerification.tenant_id)
                          .where(InvoiceVerification.status.in_(OPEN_VERIFICATIONS)).distinct()))
    return sorted(ids)


def _skip(tenant_id: str, reason: str, *, seeded: bool) -> None:
    """Log a skipped tenant once per process. A seeded tenant (or an id without a tenant row) only lacks a gateway
    when the platform key is missing: a deployment problem, so a WARNING; a self-serve tenant without a key is normal
    until it connects one."""
    if tenant_id not in _skip_logged:
        _skip_logged.add(tenant_id)
        log.log(logging.WARNING if seeded else logging.INFO,
                "Worker skips tenant %s: %s; its usage stays unclaimed and its invoices are not rechecked until it "
                "has a usable Stripe key", tenant_id, reason)


def tenant_gateways(db: Session, resolve: Resolve = resolve_gateway) -> list[tuple[str, StripeGateway, str]]:
    """(tenant id, that tenant's own gateway, its meter event name) for every tenant the worker can serve now.

    A tenant that resolves to no gateway (self-serve without a key, unreadable key, seeded without a platform key) or
    whose resolution raises is skipped, never given another tenant's or the platform's gateway. Resolution itself is
    quiet; the skip is logged here once per process by id (exception type only, never its text), and again only
    after the tenant has been usable in between.
    """
    tenants = {t.id: t for t in db.scalars(select(Tenant))}
    result = []
    for tenant_id in _worker_tenant_ids(db):
        row = tenants.get(tenant_id)
        seeded = row is None or row.source == "seeded"
        try:
            gateway = resolve(db, tenant_id)
        except Exception as exc:
            db.rollback()
            _skip(tenant_id, f"resolving its Stripe gateway failed ({type(exc).__name__})", seeded=seeded)
            continue
        if gateway is None or isinstance(gateway, Unavailable):
            _skip(tenant_id, gateway.reason if gateway is not None else "no usable Stripe key", seeded=seeded)
            continue
        _skip_logged.discard(tenant_id)
        result.append((tenant_id, gateway, meter_event_name(tenants.get(tenant_id))))
    return result


def _self_serve_ids(db: Session) -> set[str]:
    return set(db.scalars(select(Tenant.id).where(Tenant.source == "self_serve")))


def _tenant_tick(db_factory: Callable[[], Session], tenant_id: str, gateway: StripeGateway, event_name: str, *,
                 now: int, recheck: bool, pull: bool = False) -> dict:
    """One tenant's steps, each in its own session, all on this tenant's gateway and only on this tenant's rows."""
    result: dict = {"pulled": None, "metering": None, "rechecked": 0, "redriven": 0}
    if pull:
        result["pulled"] = _step(db_factory, f"event pull [{tenant_id}]", lambda db: asdict(pull_tenant_events(
            db, gateway, tenant_id=tenant_id, now=now)), None)
    result["metering"] = _step(db_factory, f"metering [{tenant_id}]", lambda db: asdict(run_metering_tick(
        db, gateway, now=now, tenant_id=tenant_id, event_name=event_name)), None)
    if recheck:
        # Scan before the recheck so an invoice it just failed to charge is retried next round, not twice now.
        due = _step(db_factory, f"redrive scan [{tenant_id}]",
                    lambda db: redrive_due(db, now=now, tenant_id=tenant_id), [])
        result["rechecked"] = _step(db_factory, f"verification recheck [{tenant_id}]",
                                    lambda db: verification.recheck_waiting(db, gateway, now=now,
                                                                            tenant_id=tenant_id), 0)
        result["redriven"] = _step(db_factory, f"charge redrive [{tenant_id}]",
                                   lambda db: redrive_charges(db, gateway, due, now=now), 0)
    return result


def tick_all(db_factory: Callable[[], Session], *, now: int, recheck: bool = True, pull: bool = True,
             resolve: Resolve = resolve_gateway) -> dict:
    """One worker iteration: every servable tenant on its own gateway (one tenant's failure never stops another),
    then the legacy outbox once. `pull`: also pull each self-serve tenant's Stripe events.
    Returns `{"tenants": {id: {pulled, metering, rechecked, redriven}}, "legacy_sent": n}`."""
    result: dict = {"tenants": {}, "legacy_sent": 0}
    pulled_ids = _step(db_factory, "self-serve tenants", _self_serve_ids, set()) if pull else set()
    for tenant_id, gateway, event_name in _step(db_factory, "tenant gateways",
                                                lambda db: tenant_gateways(db, resolve), []):
        result["tenants"][tenant_id] = _tenant_tick(db_factory, tenant_id, gateway, event_name, now=now,
                                                    recheck=recheck, pull=tenant_id in pulled_ids)
    result["legacy_sent"] = _step(db_factory, "legacy outbox", billing.flush_meter_outbox, 0)
    return result


def tick(db_factory: Callable[[], Session], gateway: StripeGateway | None, *, now: int,
         recheck: bool = True) -> dict:
    """Single-gateway iteration over every tenant's rows (pre-tenant behaviour, kept for its tests; `main` uses
    `tick_all`). Without a gateway only the legacy outbox runs."""
    result: dict = {"metering": None, "rechecked": 0, "redriven": 0, "legacy_sent": 0}
    if gateway is not None:
        result["metering"] = _step(db_factory, "metering",
                                   lambda db: asdict(run_metering_tick(db, gateway, now=now)), None)
        if recheck:
            # Scan before the recheck so an invoice it just failed to charge is retried next round, not twice now.
            due = _step(db_factory, "redrive scan", lambda db: redrive_due(db, now=now), [])
            result["rechecked"] = _step(db_factory, "verification recheck",
                                        lambda db: verification.recheck_waiting(db, gateway, now=now), 0)
            result["redriven"] = _step(db_factory, "charge redrive",
                                       lambda db: redrive_charges(db, gateway, due, now=now), 0)
    result["legacy_sent"] = _step(db_factory, "legacy outbox", billing.flush_meter_outbox, 0)
    return result


def run_loop(stop: threading.Event | None = None) -> None:
    """The worker loop; `stop` lets the API run it in a thread (EMBEDDED_WORKER) and end it on shutdown."""
    stop = stop or threading.Event()
    last_recheck: int | None = None
    last_pull: int | None = None
    while not stop.is_set():
        now = int(time.time())
        recheck = last_recheck is None or now - last_recheck >= settings.verification_recheck_seconds
        if recheck:
            last_recheck = now
        pull = last_pull is None or now - last_pull >= settings.event_pull_seconds
        if pull:
            last_pull = now
        try:
            tick_all(SessionLocal, now=now, recheck=recheck, pull=pull)
        except Exception:
            log.exception("Worker tick failed")
        stop.wait(settings.worker_interval_seconds)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # PID 1 in a container ignores SIGTERM otherwise
    log.info("Worker started: tick every %ss, verification recheck every %ss, event pull every %ss",
             settings.worker_interval_seconds, settings.verification_recheck_seconds, settings.event_pull_seconds)
    run_loop()


if __name__ == "__main__":
    main()
