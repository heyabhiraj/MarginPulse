"""Background worker process: `python -m app.worker` (docker compose service `worker`).

Every `settings.worker_interval_seconds`:
1. meter delivery (`metering.run_metering_tick`);
2. every `settings.verification_recheck_seconds`: `verification.recheck_waiting`, then re-drive invoices MarginPulse
   already decided to charge (`verified`/`released`) that are still unpaid — after a failed finalize (`last_error`,
   ruling R-18) or idle for more than 120 s (crash after the write-ahead commit, ruling R-22);
3. the legacy usage outbox (`billing.flush_meter_outbox`).

Each step runs in its own session and its failure is logged without stopping the others.
"""

from __future__ import annotations

import logging
import signal
import sys
import time
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import billing, verification
from app.config import settings
from app.database import SessionLocal
from app.metering import run_metering_tick
from app.models import InvoiceVerification
from app.stripe_gateway import StripeGateway, get_gateway

log = logging.getLogger("app.worker")

REDRIVE_IDLE_SECONDS = 120
CHARGE_DECIDED = ("verified", "released")


def _ts(value: datetime) -> int:
    if value.tzinfo is None:  # SQLite drops tzinfo; stored values are UTC
        value = value.replace(tzinfo=timezone.utc)
    return int(value.timestamp())


def redrive_due(db: Session, *, now: int) -> list[str]:
    """Decided-but-unpaid invoices whose charge failed or stalled."""
    rows = db.scalars(select(InvoiceVerification).where(InvoiceVerification.status.in_(CHARGE_DECIDED))).all()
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


def tick(db_factory: Callable[[], Session], gateway: StripeGateway | None, *, now: int,
         recheck: bool = True) -> dict:
    """One worker iteration. Without a gateway (no Stripe key) only the legacy outbox runs."""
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


def _gateway() -> StripeGateway | None:
    try:
        return get_gateway()
    except HTTPException:
        log.warning("STRIPE_SECRET_KEY is not set: meter delivery and invoice verification are paused")
        return None


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # PID 1 in a container ignores SIGTERM otherwise
    gateway = _gateway()
    log.info("Worker started: tick every %ss, verification recheck every %ss",
             settings.worker_interval_seconds, settings.verification_recheck_seconds)
    last_recheck: int | None = None
    while True:
        now = int(time.time())
        recheck = last_recheck is None or now - last_recheck >= settings.verification_recheck_seconds
        if recheck:
            last_recheck = now
        tick(SessionLocal, gateway, now=now, recheck=recheck)
        time.sleep(settings.worker_interval_seconds)


if __name__ == "__main__":
    main()
