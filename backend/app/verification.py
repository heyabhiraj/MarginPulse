"""R4 — Never charge an unverified amount.

Every draft renewal (`subscription_cycle`) invoice of a managed customer is held at Stripe (`auto_advance=false`)
and charged only once its metered usage line matches the usage ledger to the unit and the cent. Anything
uncertain leaves the invoice held. Every public function commits its own work: they are called from the Stripe
event intake (the platform webhook, or a self-serve tenant's event pull, each with the tenant's own gateway), the
invoice API routes and the background worker.

Per tenant (self-serve spec §7): each metered price is priced with its own plan version's tiers and the tenant's
`per` (1, or 1,000 for tokens), rounded half up per tier line as Stripe does (spike T0 Q1). Card plans are
finalized and paid; send-invoice (net-N) plans are finalized and sent, never paid: `verified → sent → paid`.

Statuses: verifying · waiting · verified · held · released · sent · paid · payment_failed · not_checked ·
shadow_match · shadow_mismatch.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.config import settings
from app.deps import Principal
from app.chain import GENESIS
from app.models import (Call, ChainHead, EndCustomer, InvoiceVerification, MarginPolicy, MeterBatch,
                        PricingPlan, Tenant)
from app.money import Tier, graduated_charge_cents, margin_bps, tiers_from_json
from app.stripe_gateway import InvoiceInfo, InvoiceLine, StripeGateway
from app.units import UnitSpec, tenant_unit

log = logging.getLogger(__name__)

CORRECTION_KEY = "marginpulse_verification"
SYSTEM = ("system", "system")
SHADOW_STATUSES = frozenset({"shadow_match", "shadow_mismatch"})
VERDICT_ONLY = SHADOW_STATUSES | {"not_checked"}  # payment events are recorded but never overwrite these verdicts
CHARGE_DECIDED = frozenset({"verified", "released"})  # MarginPulse has decided to charge; only payment is left
UNVERIFIED = frozenset({"verifying", "waiting", "held"})  # MarginPulse has not approved a charge (ruling R-21)
CHARGED_OUTSIDE_REASON = "charged outside MarginPulse before verification"
SHADOW_MAY_EVALUATE = frozenset({"verifying", "waiting"}) | SHADOW_STATUSES
TRANSIENT_KEYS = ("last_error", "stripe_status")
SEND_INVOICE = "send_invoice"
UNPRICEABLE = "plan tiers cannot price the ledger quantity"


@dataclass(frozen=True)
class PricedPlan:
    """How one metered Stripe price is priced: its plan, that price's own tiers and the tenant's `per`."""
    plan_key: str
    tiers: tuple[Tier, ...]  # micros per display unit; empty when unreadable, so the price never verifies
    per: int  # meter units per display unit (1, or 1,000 for tokens)


@dataclass(frozen=True)
class _Comparison:
    outcome: str  # "match" | "mismatch" | "waiting" | "blocked"
    diff: dict | None
    stripe_quantity: int | None = None
    stripe_amount_cents: int | None = None
    correction_cents: int | None = None
    ledger_quantity: int | None = None
    expected_amount_cents: int | None = None
    ledger_cost_micros: int | None = None


# --- helpers ----------------------------------------------------------------------------------------------

def _dt(ts: int) -> datetime:
    return datetime.fromtimestamp(ts, timezone.utc)


def _ts(value: datetime) -> int:
    if value.tzinfo is None:  # SQLite drops tzinfo; stored values are UTC
        value = value.replace(tzinfo=timezone.utc)
    return int(value.timestamp())


def _wall_now() -> datetime:
    return datetime.now(timezone.utc)


def _clean(diff: dict | None) -> dict | None:
    """Drop transient notes (last error, Stripe status) and keep the durable diff."""
    kept = {k: v for k, v in (diff or {}).items() if k not in TRANSIENT_KEYS}
    return kept or None


def _is_shadow(db: Session, tenant_id: str) -> bool:
    """A tenant without a policy row is treated as enforce: holding is the fail-closed choice."""
    policy = db.get(MarginPolicy, tenant_id)
    return policy is not None and policy.enforcement_mode == "shadow"


def _tiers(data) -> tuple[Tier, ...]:
    try:
        return tiers_from_json(data)
    except (ValueError, KeyError, TypeError):
        return ()


def _metered_plans(db: Session, tenant_id: str) -> dict[str, PricedPlan]:
    """Every metered price the tenant's invoices may bill, by Stripe price id.

    Each plan's current price, plus the price of every earlier version (`previous_prices`): an edit archives the old
    prices, but existing subscriptions keep billing them until a reprice moves them, so those invoices are priced
    with the tiers of the version they bill. A current price wins over an earlier entry with the same id. A tenant
    whose unit can't be read gets no tiers at all, so nothing of it verifies (fail closed).
    """
    try:
        per, readable = tenant_unit(db, tenant_id).per, True
    except ValueError:
        per, readable = 1, False
    plans = db.scalars(select(PricingPlan).where(PricingPlan.tenant_id == tenant_id)).all()
    priced: dict[str, PricedPlan] = {}
    for plan in plans:
        for entry in plan.previous_prices or []:
            if isinstance(entry, dict) and entry.get("metered_price_id"):
                tiers = _tiers(entry.get("tiers")) if readable else ()
                priced[entry["metered_price_id"]] = PricedPlan(plan.plan_key, tiers, per)
    for plan in plans:
        if plan.stripe_metered_price_id:
            tiers = _tiers(plan.tiers_json) if readable else ()
            priced[plan.stripe_metered_price_id] = PricedPlan(plan.plan_key, tiers, per)
    return priced


def _audit(db: Session, row: InvoiceVerification, action: str, *, actor: tuple[str, str] = SYSTEM,
           details: dict | None = None) -> None:
    record_audit(db, tenant_id=row.tenant_id, actor=actor[0], actor_kind=actor[1], action=action,
                 subject_type="invoice", subject_id=row.stripe_invoice_id,
                 details={"status": row.status, **(details or {})})


def _set_status(db: Session, row: InvoiceVerification, status: str, *, diff: dict | None, at: datetime,
                actor: tuple[str, str] = SYSTEM, details: dict | None = None) -> None:
    """Set status + diff; audit `invoice.<status>` only when the status actually changes."""
    changed = row.status != status
    row.status = status
    row.diff_json = diff
    row.updated_at = at
    if changed:
        _audit(db, row, f"invoice.{status}", actor=actor, details={
            "diff": diff, "stripe_quantity": row.stripe_quantity, "ledger_quantity": row.ledger_quantity,
            "stripe_amount_cents": row.stripe_amount_cents, "expected_amount_cents": row.expected_amount_cents,
            "correction_cents": row.correction_cents, **(details or {})})


# --- comparison (spec §5 R4 steps 2–4) --------------------------------------------------------------------

def _usage_line(inv: InvoiceInfo, plans: dict[str, PricedPlan]) -> InvoiceLine | str:
    """The invoice's metered usage as one line, or the reason it cannot be read.

    Stripe splits a graduated-tier usage charge into one line per tier (same price, same period): those are summed.
    Lines that bill nothing (0 minutes, 0 cents), such as the new Premium metered price after a schedule moves a
    customer at the period end, are ignored, unless they are all there is (a lone zero line is still checked
    against the ledger). Usage on more than one metered price or period stays ambiguous (fail closed).
    """
    usage = [line for line in inv.lines if line.price_id in plans]
    if not usage:
        return "no usage line on invoice"
    usage = [line for line in usage if line.quantity or line.amount_cents] or usage
    if len({(line.price_id, line.period_start, line.period_end) for line in usage}) > 1:
        return "more than one usage price or period on invoice"
    return replace(usage[0], quantity=sum(line.quantity for line in usage),
                   amount_cents=sum(line.amount_cents for line in usage))


def _compare(db: Session, row: InvoiceVerification, inv: InvoiceInfo) -> _Comparison:
    plans = _metered_plans(db, row.tenant_id)
    line = _usage_line(inv, plans)
    if isinstance(line, str):
        return _Comparison("blocked", {"reason": line})
    row.period_start, row.period_end = line.period_start, line.period_end
    corrections = [ln.amount_cents for ln in inv.lines
                   if (ln.metadata or {}).get(CORRECTION_KEY) == row.stripe_invoice_id]
    stripe = {"stripe_quantity": line.quantity, "stripe_amount_cents": line.amount_cents,
              "correction_cents": sum(corrections)}

    batches = db.scalars(select(MeterBatch).where(
        MeterBatch.tenant_id == row.tenant_id, MeterBatch.end_customer_id == row.end_customer_id,
        MeterBatch.meter_timestamp >= line.period_start, MeterBatch.meter_timestamp < line.period_end)).all()
    if any(b.status == "dead" for b in batches):
        return _Comparison("blocked", {"reason": "usage delivery failed"}, **stripe)
    pending = sum(1 for b in batches if b.status != "sent")
    if pending:
        return _Comparison("waiting", {"pending_batches": pending}, **stripe)

    ledger_qty = sum(int(b.value) for b in batches)
    priced = plans[line.price_id]
    try:
        if not priced.tiers:
            raise ValueError("no readable tiers")
        expected = graduated_charge_cents(ledger_qty, priced.tiers, priced.per)
    except (ValueError, KeyError, TypeError):
        return _Comparison("blocked", {"reason": UNPRICEABLE}, **stripe, ledger_quantity=ledger_qty)
    cost = 0
    if batches:
        cost = db.scalar(select(func.coalesce(func.sum(Call.cost_total_micros), 0)).where(
            Call.tenant_id == row.tenant_id, Call.meter_batch_id.in_([b.id for b in batches])))

    charged = line.amount_cents + sum(corrections)
    # Spec rule 4, tightened: the amount Stripe will charge must always equal the ledger's price.
    verified = charged == expected and (line.quantity == ledger_qty or bool(corrections))
    diff = None if verified else {
        "stripe_quantity": line.quantity, "ledger_quantity": ledger_qty,
        "delta_minutes": line.quantity - ledger_qty, "delta_cents": charged - expected}
    return _Comparison("match" if verified else "mismatch", diff, **stripe, ledger_quantity=ledger_qty,
                       expected_amount_cents=expected, ledger_cost_micros=int(cost))


def _record(row: InvoiceVerification, cmp: _Comparison, inv: InvoiceInfo) -> None:
    row.stripe_quantity = cmp.stripe_quantity
    row.stripe_amount_cents = cmp.stripe_amount_cents
    row.correction_cents = cmp.correction_cents
    row.ledger_quantity = cmp.ledger_quantity
    row.expected_amount_cents = cmp.expected_amount_cents
    row.ledger_cost_micros = cmp.ledger_cost_micros
    row.invoice_total_cents = inv.total_cents
    row.realized_margin_bps = (margin_bps(inv.total_cents, cmp.ledger_cost_micros)
                               if cmp.ledger_cost_micros is not None else None)


def _waited_too_long(row: InvoiceVerification, now: int) -> bool:
    return now - _ts(row.first_seen_at) > settings.verification_max_wait_seconds


# --- state transitions ------------------------------------------------------------------------------------

def _hold_charged_outside(db: Session, row: InvoiceVerification, stripe_status: str, card_last4: str | None, *,
                          at: datetime) -> None:
    """R4 failure (ruling R-21): Stripe finalized/charged an invoice MarginPulse never verified. Never `paid`."""
    already = (row.diff_json or {}).get("reason") == CHARGED_OUTSIDE_REASON
    last4 = card_last4 or row.card_last4
    row.card_last4 = last4
    row.status = "held"
    row.diff_json = {**(_clean(row.diff_json) or {}), "reason": CHARGED_OUTSIDE_REASON,
                     "stripe_status": stripe_status, "card_last4": last4}
    row.updated_at = at
    if not already:
        _audit(db, row, "invoice.charged_unverified", details={"stripe_status": stripe_status, "card_last4": last4})


def _apply_paid(db: Session, row: InvoiceVerification, card_last4: str | None, *, at: datetime) -> None:
    if row.status in UNVERIFIED:
        _hold_charged_outside(db, row, "paid", card_last4, at=at)
        return
    if row.status == "paid":
        if card_last4 and row.card_last4 != card_last4:
            row.card_last4 = card_last4
            row.updated_at = at
        return
    row.card_last4 = card_last4 or row.card_last4
    if row.status in VERDICT_ONLY:
        row.updated_at = at
        _audit(db, row, "invoice.paid", details={"card_last4": row.card_last4})
        return
    _set_status(db, row, "paid", diff=_clean(row.diff_json), at=at, details={"card_last4": row.card_last4})


def _mark_sent(db: Session, row: InvoiceVerification, result: InvoiceInfo, *, at: datetime) -> None:
    """Net-N plan (G): Stripe emailed the hosted invoice page. Payment arrives later as invoice.paid (`sent → paid`)."""
    row.hosted_invoice_url = result.hosted_invoice_url
    row.due_date = result.due_date
    _set_status(db, row, "sent", diff=_clean(row.diff_json), at=at,
                details={"hosted_invoice_url": result.hosted_invoice_url, "due_date": result.due_date})


FOOTER_TEXT_LIMIT = 300


def _one_line(text: str | None, limit: int = FOOTER_TEXT_LIMIT) -> str:
    """Interpolated customer-visible text: whitespace collapsed to single spaces on one line, at most `limit` chars."""
    return " ".join((text or "").split())[:limit]


def footer_text(db: Session, row: InvoiceVerification, *, released: bool = False) -> str:
    """The invoice footer (self-serve A): what MarginPulse verified against, or that the company released it.

    The footer is printed on the customer's invoice, so a released one names only the company (ruling S-10): the
    finance admin and their internal reason stay in the audit log.
    """
    if released:
        tenant = db.get(Tenant, row.tenant_id)
        prefix, suffix = "Usage reviewed and released by ", " via MarginPulse."
        name = _one_line(tenant.name if tenant is not None else row.tenant_id,
                         FOOTER_TEXT_LIMIT - len(prefix) - len(suffix)).rstrip()
        return f"{prefix}{name}{suffix}"
    head = db.get(ChainHead, (row.tenant_id, "calls"))
    last = head.last_hash if head is not None else GENESIS
    n = 0
    if row.period_start is not None and row.period_end is not None:
        batch_ids = select(MeterBatch.id).where(
            MeterBatch.tenant_id == row.tenant_id, MeterBatch.end_customer_id == row.end_customer_id,
            MeterBatch.status == "sent", MeterBatch.meter_timestamp >= row.period_start,
            MeterBatch.meter_timestamp < row.period_end)
        n = db.scalar(select(func.count()).select_from(Call).where(
            Call.tenant_id == row.tenant_id, Call.meter_batch_id.in_(batch_ids))) or 0
    return f"Verified against the usage ledger by MarginPulse · ledger #{last[:8]} · {n} events"


def _write_footer(db: Session, gateway: StripeGateway, row: InvoiceVerification) -> None:
    """Footer + custom field on the draft before it is finalized. Never blocks the charge: a failure is audited."""
    if row.footer_text:  # already written (a retry after a failed finalize): the invoice is still a draft
        return
    try:
        if row.status == "released":
            text = footer_text(db, row, released=True)
            fields: list[dict] = []
        else:
            text = footer_text(db, row)
            fields = [{"name": "Usage verified", "value": "MarginPulse"}]
        gateway.set_invoice_footer(row.stripe_invoice_id, footer=text, custom_fields=fields)
        row.footer_text = text
        db.commit()
    except Exception as exc:  # noqa: BLE001 - a cosmetic footer must never stop a verified charge
        db.rollback()
        log.warning("Invoice footer failed for %s", row.stripe_invoice_id, exc_info=True)
        _audit(db, row, "invoice.footer_failed", details={"error": str(exc)[:500]})
        db.commit()


def _charge(db: Session, gateway: StripeGateway, row: InvoiceVerification, *, at: datetime) -> InvoiceVerification:
    """Finalize + collect a row already committed as `verified`/`released` (write-ahead, ruling R-17).

    Card plans: finalize + pay. Send-invoice plans (self-serve G): finalize + send, never pay; the row becomes
    `sent`. A raising call leaves the row `verified`/`released` with `last_error` and re-raises: nothing is charged
    or sent (or a send is replayed under its idempotency key), and a later `verify_invoice` retries.
    """
    invoice_id = row.stripe_invoice_id
    send = row.collection_method == SEND_INVOICE
    _write_footer(db, gateway, row)
    try:
        result = gateway.finalize_and_send(invoice_id) if send else gateway.finalize_and_pay(invoice_id)
    except Exception as exc:
        db.rollback()  # row reloads from its committed write-ahead state
        if row.status in ("paid", "sent"):  # a concurrent attempt already charged / sent it
            return row
        error = str(exc)[:500]
        row.diff_json = {**(row.diff_json or {}), "last_error": error}
        row.updated_at = at
        _audit(db, row, "invoice.finalize_failed", details={"error": error})
        db.commit()
        raise
    if result.status == "paid":
        _apply_paid(db, row, result.card_last4, at=at)
    elif send and result.status == "open":
        _mark_sent(db, row, result, at=at)
    else:  # e.g. payment still processing: the invoice.paid / invoice.payment_failed webhooks settle it
        row.diff_json = {**(_clean(row.diff_json) or {}), "stripe_status": result.status}
        row.updated_at = at
    db.commit()
    return row


def _evaluate_draft(db: Session, gateway: StripeGateway, row: InvoiceVerification, inv: InvoiceInfo, *,
                    now: int) -> InvoiceVerification:
    """Enforce mode, draft invoice, hold already in place."""
    at = _dt(now)
    if row.status == "released":  # a finance admin already decided to charge as-is: never re-verify
        return _charge(db, gateway, row, at=at)
    cmp = _compare(db, row, inv)
    _record(row, cmp, inv)
    if cmp.outcome == "match":
        _set_status(db, row, "verified", diff=None, at=at)
        db.commit()  # write-ahead before any charge
        return _charge(db, gateway, row, at=at)
    if cmp.outcome == "waiting" and not _waited_too_long(row, now):
        _set_status(db, row, "waiting", diff=cmp.diff, at=at)
    elif cmp.outcome == "waiting":
        _set_status(db, row, "held", diff={"reason": "usage still not delivered"}, at=at)
    else:
        _set_status(db, row, "held", diff=cmp.diff, at=at)
    db.commit()
    return row


def _evaluate_non_draft(db: Session, gateway: StripeGateway, row: InvoiceVerification, inv: InvoiceInfo, *,
                        now: int) -> InvoiceVerification:
    """Enforce mode, invoice no longer a draft: follow Stripe's truth, retry a decided charge, never re-verify."""
    at = _dt(now)
    if row.status in UNVERIFIED and inv.status in ("paid", "open"):  # charged/finalized outside MarginPulse
        _hold_charged_outside(db, row, inv.status, inv.card_last4, at=at)
    elif inv.status == "paid" and row.status not in VERDICT_ONLY:
        _apply_paid(db, row, inv.card_last4, at=at)
    elif inv.status == "open" and row.status in CHARGE_DECIDED:
        return _charge(db, gateway, row, at=at)
    elif inv.status == "open" and row.status == "sent":
        pass  # sent and awaiting payment on Stripe's hosted page: invoice.paid settles it
    elif row.status in ("verifying", "waiting"):  # left draft some other way (void, uncollectible)
        _set_status(db, row, "held", diff={"reason": "invoice left draft before it was verified",
                                           "stripe_status": inv.status}, at=at)
    else:
        row.diff_json = {**(row.diff_json or {}), "stripe_status": inv.status}
        if inv.card_last4 and not row.card_last4:
            row.card_last4 = inv.card_last4
        row.updated_at = at
    db.commit()
    return row


def _evaluate_shadow(db: Session, row: InvoiceVerification, inv: InvoiceInfo, *, now: int) -> InvoiceVerification:
    """Shadow mode: record what enforce mode would have done; never write to Stripe."""
    at = _dt(now)
    cmp = _compare(db, row, inv)
    _record(row, cmp, inv)
    if cmp.outcome == "match":
        _set_status(db, row, "shadow_match", diff=None, at=at)
    elif cmp.outcome == "waiting" and not _waited_too_long(row, now):
        _set_status(db, row, "waiting", diff=cmp.diff, at=at)
    elif cmp.outcome == "waiting":
        _set_status(db, row, "shadow_mismatch", diff={"reason": "usage still not delivered"}, at=at)
    else:
        _set_status(db, row, "shadow_mismatch", diff=cmp.diff, at=at)
    db.commit()
    return row


def _evaluate(db: Session, gateway: StripeGateway, row: InvoiceVerification, inv: InvoiceInfo, *, now: int,
              shadow: bool, rehold: bool) -> InvoiceVerification:
    row.collection_method = inv.collection_method  # Stripe's truth decides pay vs send when the row is charged
    if shadow:
        return _evaluate_shadow(db, row, inv, now=now)
    if inv.status != "draft":
        return _evaluate_non_draft(db, gateway, row, inv, now=now)
    if rehold:
        # Idempotent; covers a row first seen in shadow mode whose tenant has since switched to enforce.
        gateway.hold_invoice(row.stripe_invoice_id)
    return _evaluate_draft(db, gateway, row, inv, now=now)


def _guarded_row(db: Session, principal: Principal, invoice_id: str) -> InvoiceVerification:
    """Lock the row and check a finance-admin action on a held enforce-mode invoice; rolls back on refusal."""
    stmt = (select(InvoiceVerification).where(InvoiceVerification.stripe_invoice_id == invoice_id)
            .with_for_update().execution_options(populate_existing=True))
    row = db.scalars(stmt).first()
    try:
        if row is None or row.tenant_id != principal.tenant_id:
            raise LookupError("Invoice not found")
        if principal.role != "finance_admin":
            raise PermissionError("Only finance admins can do this")
        if row.status in SHADOW_STATUSES or _is_shadow(db, row.tenant_id):
            raise ValueError("Shadow mode never changes invoices")
        if row.status != "held":
            raise ValueError("Only held invoices can be corrected or released")
    except Exception:
        db.rollback()
        raise
    return row


# --- public API -------------------------------------------------------------------------------------------

def on_invoice_created(db: Session, gateway: StripeGateway, *, invoice_id: str, now: int) -> InvoiceVerification | None:
    """`invoice.created` webhook. Unmanaged customer → None. An existing row is returned unchanged (Stripe retry).

    Enforce mode holds the draft BEFORE recording anything; a failing hold propagates so the webhook returns 500
    and Stripe retries while the invoice stays a draft.
    """
    existing = db.get(InvoiceVerification, invoice_id)
    if existing is not None:
        return existing
    inv = gateway.get_invoice(invoice_id)
    ec = db.scalars(select(EndCustomer).where(EndCustomer.stripe_customer_id == inv.customer)).first()
    if ec is None:
        return None

    plans = _metered_plans(db, ec.tenant_id)
    usage = [line for line in inv.lines if line.price_id in plans] or list(inv.lines)
    period = (usage[0].period_start, usage[0].period_end) if usage else (0, 0)
    at = _dt(now)
    row = InvoiceVerification(
        stripe_invoice_id=invoice_id, tenant_id=ec.tenant_id, end_customer_id=ec.id,
        period_start=period[0], period_end=period[1], status="verifying", invoice_total_cents=inv.total_cents,
        collection_method=inv.collection_method, first_seen_at=at, updated_at=at)

    if inv.billing_reason != "subscription_cycle":
        row.status = "not_checked"
        db.add(row)
        _audit(db, row, "invoice.not_checked", details={"billing_reason": inv.billing_reason})
        return _insert(db, row)

    shadow = _is_shadow(db, ec.tenant_id)
    if not shadow and inv.status == "draft":
        gateway.hold_invoice(invoice_id)  # R4 step 1: hold first
    db.add(row)
    inserted = _insert(db, row)
    if inserted is not row:  # lost a race with a concurrent delivery of the same event
        return inserted
    return _evaluate(db, gateway, row, inv, now=now, shadow=shadow, rehold=False)


def _insert(db: Session, row: InvoiceVerification) -> InvoiceVerification:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.get(InvoiceVerification, row.stripe_invoice_id)
        if existing is None:
            raise
        return existing
    return row


def verify_invoice(db: Session, gateway: StripeGateway, *, invoice_id: str, now: int) -> InvoiceVerification:
    """(Re)run R4 for one invoice: the Recheck action and the worker's waiting-row poll.

    Callers exposing this to users must check the row's tenant first.
    """
    row = db.get(InvoiceVerification, invoice_id)
    if row is None:
        raise LookupError("Invoice not found")
    if row.status in ("paid", "not_checked"):
        return row
    shadow = _is_shadow(db, row.tenant_id)
    if shadow and row.status not in SHADOW_MAY_EVALUATE:
        # Held at Stripe while the tenant enforced; only enforce mode may change it (fail closed).
        return row
    inv = gateway.get_invoice(invoice_id)
    return _evaluate(db, gateway, row, inv, now=now, shadow=shadow, rehold=True)


def _correction_description(unit: UnitSpec, *, needed: int, extra: int) -> str:
    """The customer-visible correction line. Minute plans keep today's exact copy (seeded Aurva is byte-identical);
    other units get thousands separators, a singular for one unit and the "usage ledger" fallback."""
    minutes = unit.unit == "minutes"

    def count(n: int, adjective: str) -> str:
        if minutes:
            return f"{n} {adjective} {unit.plural}"
        return f"{n:,} {adjective} {unit.singular if n == 1 else unit.plural}"

    if needed < 0 and extra > 0:
        return f"Correction: {count(extra, 'unverified')} removed (MarginPulse)"
    if needed > 0 and extra < 0:
        return f"Correction: {count(-extra, 'unbilled')} added (MarginPulse)"
    # same quantity, or a quantity that points the other way from the amount
    ledger = "call ledger" if minutes else "usage ledger"
    return f"Correction: amount adjusted to match the {ledger} (MarginPulse)"


def apply_correction(db: Session, gateway: StripeGateway, *, principal: Principal, invoice_id: str,
                     now: int) -> InvoiceVerification:
    """Finance admin: add the one invoice item that makes Stripe's amount equal the ledger's, then re-verify.

    Idempotent by recomputation (R-17): the needed amount accounts for MarginPulse corrections already on the
    invoice, so a repeated or concurrent call adds nothing.
    """
    row = _guarded_row(db, principal, invoice_id)
    try:
        inv = gateway.get_invoice(invoice_id)
        if inv.status != "draft":
            raise ValueError("The invoice is no longer a draft at Stripe; recheck it")
        cmp = _compare(db, row, inv)
        if cmp.outcome not in ("match", "mismatch"):
            reason = (cmp.diff or {}).get("reason", "usage is still being delivered")
            raise ValueError(f"This invoice cannot be corrected: {reason}")
        needed = cmp.expected_amount_cents - (cmp.stripe_amount_cents + cmp.correction_cents)
        if needed != 0:
            extra = cmp.stripe_quantity - cmp.ledger_quantity
            description = _correction_description(tenant_unit(db, row.tenant_id), needed=needed, extra=extra)
            # Same invoice, same corrections already on it, same amount needed → Stripe replays the first item, so
            # two requests that read the invoice before either item landed add it once.
            item_id = gateway.add_invoice_item(
                customer=inv.customer, invoice_id=invoice_id, amount_cents=needed, description=description,
                metadata={CORRECTION_KEY: invoice_id},
                idempotency_key=f"{invoice_id}:{cmp.correction_cents}:{needed}")
            row.updated_at = _dt(now)
            _audit(db, row, "invoice.corrected", actor=(principal.actor, principal.kind), details={
                "amount_cents": needed, "description": description, "invoice_item_id": item_id,
                "stripe_quantity": cmp.stripe_quantity, "ledger_quantity": cmp.ledger_quantity})
        db.commit()
    except Exception:
        db.rollback()
        raise
    inv = gateway.get_invoice(invoice_id)
    return _evaluate(db, gateway, row, inv, now=now, shadow=False, rehold=False)


def release_invoice(db: Session, gateway: StripeGateway, *, principal: Principal, invoice_id: str,
                    reason: str) -> InvoiceVerification:
    """Finance admin: charge (or, for a send-invoice plan, send) a held invoice as Stripe has it. `released` is
    committed before finalize_and_pay / finalize_and_send."""
    row = _guarded_row(db, principal, invoice_id)
    reason = (reason or "").strip()
    if len(reason) < 10:
        db.rollback()
        raise ValueError("Reason must be at least 10 characters")
    at = _wall_now()
    _set_status(db, row, "released", diff={**(_clean(row.diff_json) or {}), "release_reason": reason}, at=at,
                actor=(principal.actor, principal.kind), details={"reason": reason})
    db.commit()  # write-ahead
    return _charge(db, gateway, row, at=at)


def recheck_waiting(db: Session, gateway: StripeGateway, *, now: int, tenant_id: str | None = None) -> int:
    """Worker poll: re-run R4 for `waiting` rows and for `verifying` rows stuck longer than one recheck interval.

    With `tenant_id`, only that tenant's rows: `gateway` is that tenant's own. Returns how many were rechecked; one
    failing invoice never stops the others.
    """
    where = [InvoiceVerification.status.in_(("waiting", "verifying"))]
    if tenant_id is not None:
        where.append(InvoiceVerification.tenant_id == tenant_id)
    rows = db.scalars(select(InvoiceVerification).where(*where)).all()
    due = [r.stripe_invoice_id for r in rows
           if r.status == "waiting" or now - _ts(r.updated_at) >= settings.verification_recheck_seconds]
    done = 0
    for invoice_id in due:
        try:
            verify_invoice(db, gateway, invoice_id=invoice_id, now=now)
        except Exception:
            db.rollback()
            log.exception("Invoice verification recheck failed for %s", invoice_id)
            continue
        done += 1
    return done


def on_invoice_finalized(db: Session, gateway: StripeGateway, *, invoice_id: str, now: int) -> None:
    """`invoice.finalized`. MarginPulse finalizes the invoices it decided to charge itself, so this is mostly Stripe's
    echo. The exception is an enforce-mode net-N invoice MarginPulse never verified: nothing is charged until the
    customer pays (maybe 30 days later), so it is flagged now. One read on the tenant's gateway, never a Stripe write.
    """
    row = db.get(InvoiceVerification, invoice_id)
    if row is None or row.status not in UNVERIFIED or row.collection_method != SEND_INVOICE:
        return
    if _is_shadow(db, row.tenant_id):  # shadow mode lets Stripe finalize on its own: that is not "outside"
        return
    inv = gateway.get_invoice(invoice_id)
    if inv.status in ("open", "paid"):
        _hold_charged_outside(db, row, inv.status, inv.card_last4, at=_dt(now))
        db.commit()


def mark_paid(db: Session, *, invoice_id: str, card_last4: str | None) -> None:
    """`invoice.paid` webhook. Unknown invoices are ignored; shadow / not-checked verdicts are kept."""
    row = db.get(InvoiceVerification, invoice_id)
    if row is None:
        return
    _apply_paid(db, row, card_last4, at=_wall_now())
    db.commit()


def mark_payment_failed(db: Session, *, invoice_id: str) -> None:
    """`invoice.payment_failed` webhook. Never downgrades `paid` (webhooks can arrive out of order)."""
    row = db.get(InvoiceVerification, invoice_id)
    if row is None or row.status == "paid":
        return
    at = _wall_now()
    if row.status in VERDICT_ONLY:
        row.updated_at = at
        _audit(db, row, "invoice.payment_failed")
    elif row.status in UNVERIFIED:  # no transition: the failed charge was not ours; just note it
        row.diff_json = {**(row.diff_json or {}), "stripe_payment_failed": True}
        row.updated_at = at
    else:
        _set_status(db, row, "payment_failed", diff=_clean(row.diff_json), at=at)
    db.commit()
