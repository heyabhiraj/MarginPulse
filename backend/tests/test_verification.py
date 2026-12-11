import json
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from app.deps import Principal
from app.models import AuditEvent, InvoiceVerification, MarginPolicy, MeterBatch, PricingPlan, Tenant
from app.money import Tier, tiers_to_json
from app.stripe_gateway import InvoiceInfo, InvoiceLine
from app.webhooks import handle_event, process_event
from app.worker import redrive_due
from app.verification import (
    apply_correction,
    mark_paid,
    mark_payment_failed,
    on_invoice_created,
    recheck_waiting,
    release_invoice,
    verify_invoice,
)
from tests.factories import add_calls, ts
from tests.fakes import kwargs_of

P0, P1 = ts("2026-12-10"), ts("2027-01-10")

def sent(db, tenant, name, minutes):
    add_calls(db, tenant.customers[name], minutes=minutes, cost_micros_per_min=125_000, calls=10, batch_status="sent", meter_timestamp=P0 + 3600)

def test_match_is_finalized_and_paid(db, tenant, fake_stripe):
    sent(db, tenant, "lantern", 60_050)
    fake_stripe.add_draft_invoice("in_l", "cus_lantern", 60_050, 610_450, P0, P1)
    v = on_invoice_created(db, fake_stripe, invoice_id="in_l", now=P1 + 600)
    names = [n for n, _ in fake_stripe.calls]
    assert v.status == "paid" and names.index("hold_invoice") < names.index("finalize_and_pay")

def test_mismatch_is_held_with_diff_then_corrected(db, tenant, fake_stripe, finance_principal):
    sent(db, tenant, "bluefin", 40_120)
    fake_stripe.add_draft_invoice("in_b", "cus_bluefin", 40_140, 421_400, P0, P1)
    v = on_invoice_created(db, fake_stripe, invoice_id="in_b", now=P1 + 600)
    assert v.status == "held" and v.diff_json == {"stripe_quantity": 40_140, "ledger_quantity": 40_120, "delta_minutes": 20, "delta_cents": 200}
    assert not any(n == "finalize_and_pay" for n, _ in fake_stripe.calls)
    v = apply_correction(db, fake_stripe, principal=finance_principal, invoice_id="in_b", now=P1 + 900)
    item = [k for n, k in fake_stripe.calls if n == "add_invoice_item"][0]
    assert item["amount_cents"] == -200 and item["description"] == "Correction: 20 unverified minutes removed (MarginPulse)"
    assert v.status == "paid"

def test_pending_usage_waits_then_holds(db, tenant, fake_stripe):
    add_calls(db, tenant.customers["northwind"], minutes=100, cost_micros_per_min=55_000, calls=1, batch_status="pending", meter_timestamp=P0 + 60)
    fake_stripe.add_draft_invoice("in_n", "cus_northwind", 100, 1_200, P0, P1)
    assert on_invoice_created(db, fake_stripe, invoice_id="in_n", now=P1 + 600).status == "waiting"
    recheck_waiting(db, fake_stripe, now=P1 + 600 + 3001)
    v = db.get(InvoiceVerification, "in_n")
    assert v.status == "held" and v.diff_json == {"reason": "usage still not delivered"}

def test_on_invoice_created_is_idempotent(db, tenant, fake_stripe):
    sent(db, tenant, "lantern", 60_050)
    fake_stripe.add_draft_invoice("in_l", "cus_lantern", 60_050, 610_450, P0, P1)
    on_invoice_created(db, fake_stripe, invoice_id="in_l", now=P1 + 600)
    on_invoice_created(db, fake_stripe, invoice_id="in_l", now=P1 + 601)
    assert [n for n, _ in fake_stripe.calls].count("hold_invoice") == 1
    assert [n for n, _ in fake_stripe.calls].count("finalize_and_pay") == 1

def test_shadow_mode_never_touches_invoice(db, tenant, fake_stripe):
    from app.models import MarginPolicy
    db.get(MarginPolicy, "aurva").enforcement_mode = "shadow"; db.commit()
    sent(db, tenant, "bluefin", 40_120)
    fake_stripe.add_draft_invoice("in_b", "cus_bluefin", 40_140, 421_400, P0, P1)
    assert on_invoice_created(db, fake_stripe, invoice_id="in_b", now=P1).status == "shadow_mismatch"
    assert not [n for n, _ in fake_stripe.calls if n in ("hold_invoice", "add_invoice_item", "finalize_and_pay")]

def test_non_cycle_invoice_not_checked(db, tenant, fake_stripe):
    fake_stripe.add_draft_invoice("in_c", "cus_lantern", 0, 0, P0, P1, billing_reason="subscription_create")
    assert on_invoice_created(db, fake_stripe, invoice_id="in_c", now=P0).status == "not_checked"


# --- beyond the brief -------------------------------------------------------------------------------------

def actions(db, invoice_id):
    return [e.action for e in db.query(AuditEvent).filter_by(subject_id=invoice_id).order_by(AuditEvent.id)]


def held_bluefin(db, tenant, fake_stripe):
    sent(db, tenant, "bluefin", 40_120)
    fake_stripe.add_draft_invoice("in_b", "cus_bluefin", 40_140, 421_400, P0, P1)
    v = on_invoice_created(db, fake_stripe, invoice_id="in_b", now=P1 + 600)
    assert v.status == "held"
    return v


def test_release_requires_reason_then_pays(db, tenant, fake_stripe, finance_principal):
    held_bluefin(db, tenant, fake_stripe)
    with pytest.raises(ValueError):
        release_invoice(db, fake_stripe, principal=finance_principal, invoice_id="in_b", reason="")
    with pytest.raises(ValueError):
        release_invoice(db, fake_stripe, principal=finance_principal, invoice_id="in_b", reason="   too short  ")
    assert db.get(InvoiceVerification, "in_b").status == "held"
    assert not any(n == "finalize_and_pay" for n, _ in fake_stripe.calls)
    v = release_invoice(db, fake_stripe, principal=finance_principal, invoice_id="in_b", reason="Customer approved overage")
    assert v.status == "paid" and v.card_last4 == "4242"
    assert v.diff_json["release_reason"] == "Customer approved overage"
    assert not any(n == "add_invoice_item" for n, _ in fake_stripe.calls)
    trail = actions(db, "in_b")
    assert trail.index("invoice.held") < trail.index("invoice.released") < trail.index("invoice.paid")
    released = db.query(AuditEvent).filter_by(subject_id="in_b", action="invoice.released").one()
    assert released.actor == "finance@aurva.example" and released.actor_kind == "user"


def test_second_correction_adds_nothing(db, tenant, fake_stripe, finance_principal):
    held_bluefin(db, tenant, fake_stripe)
    # A previous correction reached Stripe but its DB commit was lost: the row is still `held`.
    fake_stripe.add_invoice_item(customer="cus_bluefin", invoice_id="in_b", amount_cents=-200,
                                 description="Correction: 20 unverified minutes removed (MarginPulse)",
                                 metadata={"marginpulse_verification": "in_b"})
    v = apply_correction(db, fake_stripe, principal=finance_principal, invoice_id="in_b", now=P1 + 900)
    assert v.status == "paid" and v.correction_cents == -200
    assert [n for n, _ in fake_stripe.calls].count("add_invoice_item") == 1  # only the pre-existing one
    with pytest.raises(ValueError):  # no longer held → nothing more to correct
        apply_correction(db, fake_stripe, principal=finance_principal, invoice_id="in_b", now=P1 + 950)
    assert [n for n, _ in fake_stripe.calls].count("add_invoice_item") == 1
    assert fake_stripe.invoices["in_b"].total_cents == 421_200


def test_finalize_failure_leaves_invoice_verified_and_retryable(db, tenant, fake_stripe):
    sent(db, tenant, "lantern", 60_050)
    fake_stripe.add_draft_invoice("in_l", "cus_lantern", 60_050, 610_450, P0, P1)
    fake_stripe.fail_next["finalize_and_pay"] = RuntimeError("Stripe is down")
    with pytest.raises(RuntimeError):
        on_invoice_created(db, fake_stripe, invoice_id="in_l", now=P1 + 600)
    db.expire_all()
    v = db.get(InvoiceVerification, "in_l")
    assert v.status == "verified" and v.diff_json["last_error"] == "Stripe is down"
    assert fake_stripe.invoices["in_l"].status == "draft" and "in_l" in fake_stripe.held
    assert "invoice.finalize_failed" in actions(db, "in_l")
    # webhook retry is a no-op; a later recheck pays it
    assert on_invoice_created(db, fake_stripe, invoice_id="in_l", now=P1 + 650).status == "verified"
    v = verify_invoice(db, fake_stripe, invoice_id="in_l", now=P1 + 700)
    assert v.status == "paid" and v.card_last4 == "4242" and "last_error" not in (v.diff_json or {})
    assert [n for n, _ in fake_stripe.calls].count("finalize_and_pay") == 2


def test_open_invoice_of_released_row_is_paid_on_recheck(db, tenant, fake_stripe, finance_principal):
    held_bluefin(db, tenant, fake_stripe)
    fake_stripe.fail_next["finalize_and_pay"] = RuntimeError("card network timeout")
    with pytest.raises(RuntimeError):
        release_invoice(db, fake_stripe, principal=finance_principal, invoice_id="in_b", reason="Customer approved overage")
    db.expire_all()
    assert db.get(InvoiceVerification, "in_b").status == "released"
    # Stripe finalized it but the payment did not complete: recheck retries payment, never re-verifies
    fake_stripe.invoices["in_b"] = replace(fake_stripe.invoices["in_b"], status="open")
    v = verify_invoice(db, fake_stripe, invoice_id="in_b", now=P1 + 1200)
    assert v.status == "paid" and v.diff_json["release_reason"] == "Customer approved overage"
    assert not any(n == "add_invoice_item" for n, _ in fake_stripe.calls)


def test_dead_batch_holds_invoice(db, tenant, fake_stripe):
    sent(db, tenant, "northwind", 18_000)
    add_calls(db, tenant.customers["northwind"], minutes=10, cost_micros_per_min=55_000, calls=1,
              batch_status="dead", meter_timestamp=P0 + 7200)
    fake_stripe.add_draft_invoice("in_n", "cus_northwind", 18_000, 200_000, P0, P1)
    v = on_invoice_created(db, fake_stripe, invoice_id="in_n", now=P1 + 600)
    assert v.status == "held" and v.diff_json == {"reason": "usage delivery failed"}
    assert not any(n == "finalize_and_pay" for n, _ in fake_stripe.calls)
    assert recheck_waiting(db, fake_stripe, now=P1 + 4000) == 0  # held rows are not polled


def test_unmanaged_customer_returns_none(db, tenant, fake_stripe):
    fake_stripe.add_draft_invoice("in_x", "cus_stranger", 100, 1_200, P0, P1)
    assert on_invoice_created(db, fake_stripe, invoice_id="in_x", now=P1) is None
    assert [n for n, _ in fake_stripe.calls] == ["get_invoice"]
    assert db.get(InvoiceVerification, "in_x") is None


def test_hold_failure_propagates_and_records_nothing(db, tenant, fake_stripe):
    sent(db, tenant, "lantern", 60_050)
    fake_stripe.add_draft_invoice("in_l", "cus_lantern", 60_050, 610_450, P0, P1)
    fake_stripe.fail_next["hold_invoice"] = RuntimeError("Stripe is down")
    with pytest.raises(RuntimeError):
        on_invoice_created(db, fake_stripe, invoice_id="in_l", now=P1 + 600)
    assert db.get(InvoiceVerification, "in_l") is None
    assert not any(n == "finalize_and_pay" for n, _ in fake_stripe.calls)
    assert on_invoice_created(db, fake_stripe, invoice_id="in_l", now=P1 + 660).status == "paid"  # Stripe retry


def test_only_finance_admin_in_enforce_mode_can_act(db, tenant, fake_stripe, finance_principal):
    held_bluefin(db, tenant, fake_stripe)
    sales = Principal("aurva", "user", "sales@aurva.example", "deal_desk")
    other = Principal("other", "user", "finance@other.example", "finance_admin")
    with pytest.raises(PermissionError):
        apply_correction(db, fake_stripe, principal=sales, invoice_id="in_b", now=P1 + 900)
    with pytest.raises(PermissionError):
        release_invoice(db, fake_stripe, principal=sales, invoice_id="in_b", reason="Customer approved overage")
    with pytest.raises(LookupError):
        apply_correction(db, fake_stripe, principal=other, invoice_id="in_b", now=P1 + 900)
    db.get(MarginPolicy, "aurva").enforcement_mode = "shadow"; db.commit()
    with pytest.raises(ValueError, match="Shadow mode never changes invoices"):
        apply_correction(db, fake_stripe, principal=finance_principal, invoice_id="in_b", now=P1 + 900)
    with pytest.raises(ValueError, match="Shadow mode never changes invoices"):
        release_invoice(db, fake_stripe, principal=finance_principal, invoice_id="in_b", reason="Customer approved overage")
    assert not [n for n, _ in fake_stripe.calls if n in ("add_invoice_item", "finalize_and_pay")]
    assert db.get(InvoiceVerification, "in_b").status == "held"


def test_waiting_then_delivered_is_paid_and_audited_once(db, tenant, fake_stripe):
    add_calls(db, tenant.customers["northwind"], minutes=100, cost_micros_per_min=55_000, calls=1,
              batch_status="pending", meter_timestamp=P0 + 60)
    fake_stripe.add_draft_invoice("in_n", "cus_northwind", 100, 1_200, P0, P1)
    on_invoice_created(db, fake_stripe, invoice_id="in_n", now=P1 + 600)
    assert recheck_waiting(db, fake_stripe, now=P1 + 630) == 1
    assert actions(db, "in_n").count("invoice.waiting") == 1
    v = db.get(InvoiceVerification, "in_n")
    assert v.status == "waiting" and v.diff_json == {"pending_batches": 1}
    from app.models import MeterBatch
    db.query(MeterBatch).update({"status": "sent"}); db.commit()
    recheck_waiting(db, fake_stripe, now=P1 + 660)
    v = db.get(InvoiceVerification, "in_n")
    assert v.status == "paid" and v.ledger_quantity == 100 and v.ledger_cost_micros == 5_500_000
    assert v.realized_margin_bps == 5417  # (1200¢ − $5.50) / 1200¢
    assert actions(db, "in_n") == ["invoice.waiting", "invoice.verified", "invoice.paid"]


def test_payment_webhooks_never_regress_paid(db, tenant, fake_stripe, finance_principal):
    held_bluefin(db, tenant, fake_stripe)
    release_invoice(db, fake_stripe, principal=finance_principal, invoice_id="in_b", reason="Customer approved overage")
    db.get(InvoiceVerification, "in_b").status = "payment_failed"; db.commit()
    mark_payment_failed(db, invoice_id="in_b")
    assert db.get(InvoiceVerification, "in_b").status == "payment_failed"
    mark_paid(db, invoice_id="in_b", card_last4="4242")
    mark_payment_failed(db, invoice_id="in_b")  # late, out-of-order delivery
    v = db.get(InvoiceVerification, "in_b")
    assert v.status == "paid" and v.card_last4 == "4242"
    mark_paid(db, invoice_id="in_unknown", card_last4="4242")  # unknown invoice → no-op
    mark_payment_failed(db, invoice_id="in_unknown")


CHARGED = "charged outside MarginPulse before verification"


def test_paid_outside_marginpulse_stays_held(db, tenant, fake_stripe):
    held_bluefin(db, tenant, fake_stripe)
    mark_paid(db, invoice_id="in_b", card_last4="4242")
    mark_paid(db, invoice_id="in_b", card_last4="4242")
    v = db.get(InvoiceVerification, "in_b")
    assert v.status == "held" and v.card_last4 == "4242"
    assert v.diff_json["reason"] == CHARGED and v.diff_json["stripe_status"] == "paid"
    assert v.diff_json["card_last4"] == "4242" and v.diff_json["delta_minutes"] == 20
    assert actions(db, "in_b").count("invoice.charged_unverified") == 1
    assert "invoice.paid" not in actions(db, "in_b")


def test_late_invoice_created_for_charged_invoice_is_held(db, tenant, fake_stripe):
    sent(db, tenant, "lantern", 60_050)
    inv = fake_stripe.add_draft_invoice("in_l", "cus_lantern", 60_050, 610_450, P0, P1)
    fake_stripe.invoices["in_l"] = replace(inv, status="paid", card_last4="4242")
    v = on_invoice_created(db, fake_stripe, invoice_id="in_l", now=P1 + 600)
    assert v.status == "held" and v.diff_json == {"reason": CHARGED, "stripe_status": "paid", "card_last4": "4242"}
    names = [n for n, _ in fake_stripe.calls]
    assert "hold_invoice" not in names and "finalize_and_pay" not in names
    assert actions(db, "in_l").count("invoice.charged_unverified") == 1
    on_invoice_created(db, fake_stripe, invoice_id="in_l", now=P1 + 601)
    assert actions(db, "in_l").count("invoice.charged_unverified") == 1


def test_verified_row_still_moves_to_paid(db, tenant, fake_stripe):
    sent(db, tenant, "lantern", 60_050)
    fake_stripe.add_draft_invoice("in_l", "cus_lantern", 60_050, 610_450, P0, P1)
    on_invoice_created(db, fake_stripe, invoice_id="in_l", now=P1 + 600)
    db.get(InvoiceVerification, "in_l").status = "verified"; db.commit()
    mark_paid(db, invoice_id="in_l", card_last4="4242")
    assert db.get(InvoiceVerification, "in_l").status == "paid"


def test_payment_failed_on_held_row_does_not_transition(db, tenant, fake_stripe):
    held_bluefin(db, tenant, fake_stripe)
    before = actions(db, "in_b")
    mark_payment_failed(db, invoice_id="in_b")
    mark_payment_failed(db, invoice_id="in_b")
    v = db.get(InvoiceVerification, "in_b")
    assert v.status == "held" and v.diff_json["stripe_payment_failed"] is True
    assert v.diff_json["delta_minutes"] == 20
    assert actions(db, "in_b") == before


def _tiered_draft(fake_stripe, invoice_id, customer, tiers, *, price_id="price_std", extra=()):
    """The live Stripe shape (2025-11-17.clover, graduated tiers): one metered line per tier, same price and period,
    plus the licensed platform-fee line for the NEXT period."""
    from app.stripe_gateway import InvoiceInfo, InvoiceLine
    lines = [InvoiceLine(id=f"il_{invoice_id}_fee", price_id="price_platform", quantity=1, amount_cents=50_000,
                         period_start=P1, period_end=P1 + 31 * 86400, metadata={})]
    lines += [InvoiceLine(id=f"il_{invoice_id}_t{i}", price_id=price_id, quantity=q, amount_cents=a,
                          period_start=P0, period_end=P1, metadata={}) for i, (q, a) in enumerate(tiers)]
    lines += list(extra)
    inv = InvoiceInfo(id=invoice_id, customer=customer, status="draft", billing_reason="subscription_cycle",
                      total_cents=sum(ln.amount_cents for ln in lines), lines=tuple(lines), card_last4=None)
    fake_stripe.invoices[invoice_id] = inv
    return inv


def test_graduated_tier_lines_are_summed_and_paid(db, tenant, fake_stripe):
    sent(db, tenant, "lantern", 60_050)
    _tiered_draft(fake_stripe, "in_l", "cus_lantern", [(10_000, 120_000), (40_000, 400_000), (10_050, 90_450)])
    v = on_invoice_created(db, fake_stripe, invoice_id="in_l", now=P1 + 600)
    assert (v.status, v.stripe_quantity, v.stripe_amount_cents, v.expected_amount_cents) == ("paid", 60_050, 610_450, 610_450)
    assert (v.period_start, v.period_end) == (P0, P1)


def test_graduated_tier_mismatch_is_held_then_corrected(db, tenant, fake_stripe, finance_principal):
    sent(db, tenant, "bluefin", 40_120)
    _tiered_draft(fake_stripe, "in_b", "cus_bluefin", [(10_000, 120_000), (30_140, 301_400)])
    v = on_invoice_created(db, fake_stripe, invoice_id="in_b", now=P1 + 600)
    assert v.status == "held" and v.diff_json == {"stripe_quantity": 40_140, "ledger_quantity": 40_120,
                                                  "delta_minutes": 20, "delta_cents": 200}
    v = apply_correction(db, fake_stripe, principal=finance_principal, invoice_id="in_b", now=P1 + 900)
    item = [k for n, k in fake_stripe.calls if n == "add_invoice_item"][0]
    assert item["amount_cents"] == -200 and item["description"] == "Correction: 20 unverified minutes removed (MarginPulse)"
    assert v.status == "paid"


def test_two_metered_prices_on_one_invoice_stay_held(db, tenant, fake_stripe):
    from app.stripe_gateway import InvoiceLine
    sent(db, tenant, "northwind", 18_010)
    premium = InvoiceLine(id="il_prem", price_id="price_prem", quantity=10, amount_cents=180, period_start=P0,
                          period_end=P1, metadata={})
    _tiered_draft(fake_stripe, "in_n", "cus_northwind", [(10_000, 120_000), (8_000, 80_000)], extra=[premium])
    v = on_invoice_created(db, fake_stripe, invoice_id="in_n", now=P1 + 600)
    assert v.status == "held" and v.diff_json == {"reason": "more than one usage price or period on invoice"}
    assert not any(n == "finalize_and_pay" for n, _ in fake_stripe.calls)


def test_same_price_different_periods_is_held(db, tenant, fake_stripe):
    from app.stripe_gateway import InvoiceLine
    sent(db, tenant, "northwind", 18_010)
    other = InvoiceLine(id="il_other", price_id="price_std", quantity=10, amount_cents=100, period_start=P1,
                        period_end=P1 + 31 * 86400, metadata={})
    _tiered_draft(fake_stripe, "in_p", "cus_northwind", [(10_000, 120_000), (8_000, 80_000)], extra=[other])
    v = on_invoice_created(db, fake_stripe, invoice_id="in_p", now=P1 + 600)
    assert v.status == "held" and v.diff_json == {"reason": "more than one usage price or period on invoice"}
    assert not any(n == "finalize_and_pay" for n, _ in fake_stripe.calls)


def test_zero_quantity_tier_line_is_harmless(db, tenant, fake_stripe):
    sent(db, tenant, "lantern", 60_050)
    _tiered_draft(fake_stripe, "in_z", "cus_lantern",
                  [(10_000, 120_000), (40_000, 400_000), (10_050, 90_450), (0, 0)])
    v = on_invoice_created(db, fake_stripe, invoice_id="in_z", now=P1 + 600)
    assert (v.status, v.stripe_quantity, v.stripe_amount_cents) == ("paid", 60_050, 610_450)


def test_amount_only_mismatch_correction_describes_amount(db, tenant, fake_stripe, finance_principal):
    sent(db, tenant, "bluefin", 40_120)
    # Same minutes as the ledger, but Stripe priced them 300 cents too high (e.g. a tier mismatch).
    fake_stripe.add_draft_invoice("in_b", "cus_bluefin", 40_120, 421_500, P0, P1)
    assert on_invoice_created(db, fake_stripe, invoice_id="in_b", now=P1 + 600).status == "held"
    v = apply_correction(db, fake_stripe, principal=finance_principal, invoice_id="in_b", now=P1 + 900)
    items = [k for n, k in fake_stripe.calls if n == "add_invoice_item"]
    assert len(items) == 1
    assert items[0]["amount_cents"] == -300
    assert items[0]["description"] == "Correction: amount adjusted to match the call ledger (MarginPulse)"
    assert v.status == "paid"


def test_zero_line_on_the_new_premium_price_never_makes_the_invoice_ambiguous(db, tenant, fake_stripe):
    # After a schedule moves Bluefin to Premium at the period end, the renewal can carry a 0/0 line on the
    # premium metered price next to the standard usage tiers. It charges nothing, so it must not hold the invoice.
    from app.stripe_gateway import InvoiceLine
    sent(db, tenant, "bluefin", 40_120)
    premium = InvoiceLine(id="il_prem", price_id="price_prem", quantity=0, amount_cents=0, period_start=P1,
                          period_end=P1 + 31 * 86400, metadata={})
    inv = _tiered_draft(fake_stripe, "in_b", "cus_bluefin", [(10_000, 120_000), (30_120, 301_200)])
    fake_stripe.invoices["in_b"] = replace(inv, lines=(premium, *inv.lines))  # the zero line first: order is not ours
    v = on_invoice_created(db, fake_stripe, invoice_id="in_b", now=P1 + 600)
    assert (v.status, v.stripe_quantity, v.stripe_amount_cents, v.expected_amount_cents) == ("paid", 40_120, 421_200, 421_200)
    assert (v.period_start, v.period_end) == (P0, P1)
    assert any(n == "finalize_and_pay" for n, _ in fake_stripe.calls)


def test_zero_premium_line_does_not_hide_a_standard_mismatch(db, tenant, fake_stripe):
    from app.stripe_gateway import InvoiceLine
    sent(db, tenant, "bluefin", 40_120)
    premium = InvoiceLine(id="il_prem", price_id="price_prem", quantity=0, amount_cents=0, period_start=P0,
                          period_end=P1, metadata={})
    _tiered_draft(fake_stripe, "in_b", "cus_bluefin", [(10_000, 120_000), (30_140, 301_400)], extra=[premium])
    v = on_invoice_created(db, fake_stripe, invoice_id="in_b", now=P1 + 600)
    assert v.status == "held" and v.diff_json == {"stripe_quantity": 40_140, "ledger_quantity": 40_120,
                                                  "delta_minutes": 20, "delta_cents": 200}


def test_a_lone_zero_usage_line_is_still_verified_against_the_ledger(db, tenant, fake_stripe):
    sent(db, tenant, "northwind", 100)  # the ledger has minutes, Stripe billed none: never charge as-is
    _tiered_draft(fake_stripe, "in_n", "cus_northwind", [(0, 0)])
    v = on_invoice_created(db, fake_stripe, invoice_id="in_n", now=P1 + 600)
    assert v.status == "held" and v.diff_json["delta_minutes"] == -100


# --- M1: corrections are idempotent at Stripe and described by the amount's sign ------------------------------

def test_correction_carries_an_idempotency_key_from_the_invoice_state(db, tenant, fake_stripe, finance_principal):
    held_bluefin(db, tenant, fake_stripe)
    apply_correction(db, fake_stripe, principal=finance_principal, invoice_id="in_b", now=P1 + 900)
    item = [k for n, k in fake_stripe.calls if n == "add_invoice_item"][0]
    assert item["idempotency_key"] == "in_b:0:-200"  # invoice, corrections already on it, amount needed


def test_two_corrections_from_the_same_invoice_read_add_one_item(db, tenant, fake_stripe, finance_principal):
    # Two requests (a double click, a retry after a lost response) read the invoice before either item landed.
    held_bluefin(db, tenant, fake_stripe)
    stale = fake_stripe.invoices["in_b"]
    real_get = fake_stripe.get_invoice
    reads = {"n": 0}

    def lagging_get(invoice_id):
        reads["n"] += 1
        return stale if reads["n"] <= 3 else real_get(invoice_id)  # both requests' reads miss the first item

    fake_stripe.get_invoice = lagging_get
    assert apply_correction(db, fake_stripe, principal=finance_principal, invoice_id="in_b", now=P1 + 900).status == "held"
    v = apply_correction(db, fake_stripe, principal=finance_principal, invoice_id="in_b", now=P1 + 950)
    keys = [k["idempotency_key"] for n, k in fake_stripe.calls if n == "add_invoice_item"]
    assert keys == ["in_b:0:-200", "in_b:0:-200"]
    corrections = [ln for ln in fake_stripe.invoices["in_b"].lines if ln.metadata.get("marginpulse_verification")]
    assert len(corrections) == 1 and v.status == "paid" and fake_stripe.invoices["in_b"].total_cents == 421_200


@pytest.mark.parametrize("stripe_qty, stripe_cents, needed", [
    (40_140, 421_000, 200),   # more minutes than the ledger, yet priced too low: nothing is "removed"
    (40_100, 421_500, -300),  # fewer minutes than the ledger, yet priced too high: nothing is "added"
])
def test_correction_wording_follows_the_amount_when_minutes_point_the_other_way(
        db, tenant, fake_stripe, finance_principal, stripe_qty, stripe_cents, needed):
    sent(db, tenant, "bluefin", 40_120)  # the ledger prices 40,120 min at 421,200 cents
    fake_stripe.add_draft_invoice("in_b", "cus_bluefin", stripe_qty, stripe_cents, P0, P1)
    assert on_invoice_created(db, fake_stripe, invoice_id="in_b", now=P1 + 600).status == "held"
    v = apply_correction(db, fake_stripe, principal=finance_principal, invoice_id="in_b", now=P1 + 900)
    item = [k for n, k in fake_stripe.calls if n == "add_invoice_item"][0]
    assert item["amount_cents"] == needed
    assert item["description"] == "Correction: amount adjusted to match the call ledger (MarginPulse)"
    assert v.status == "paid"


def test_unbilled_minutes_are_added(db, tenant, fake_stripe, finance_principal):
    sent(db, tenant, "bluefin", 40_120)
    fake_stripe.add_draft_invoice("in_b", "cus_bluefin", 40_100, 421_000, P0, P1)
    on_invoice_created(db, fake_stripe, invoice_id="in_b", now=P1 + 600)
    apply_correction(db, fake_stripe, principal=finance_principal, invoice_id="in_b", now=P1 + 900)
    item = [k for n, k in fake_stripe.calls if n == "add_invoice_item"][0]
    assert item["amount_cents"] == 200 and item["description"] == "Correction: 20 unbilled minutes added (MarginPulse)"


# --- Task 13: per-tenant verification (tokens, per 1,000), previous prices, net-30 send-invoice (G) ------------

ACME = "acme-legal-x7k2"
NOW = P1 + 600
ACME_FINANCE = Principal(ACME, "user", "finance@acme.example", "finance_admin")


def _enforce(db, tenant_id=ACME):
    db.get(MarginPolicy, tenant_id).enforcement_mode = "enforce"
    db.commit()


def _tokens(db, ec, tokens):
    """One sent meter batch of `tokens` inside the period (the ledger the invoice is checked against)."""
    add_calls(db, ec, minutes=tokens, cost_micros_per_min=1, calls=1, batch_status="sent", meter_timestamp=P0 + 3600)


def _growth_draft(fake_stripe, invoice_id, tiers, *, price_id="price_growth_usage",
                  collection_method="charge_automatically", days_until_due=None):
    """Live shape: one usage line per tier with usage (previous period) plus the $10 fee line (next period)."""
    lines = [InvoiceLine(id=f"il_{invoice_id}_fee", price_id="price_growth_fee", quantity=1, amount_cents=1000,
                         period_start=P1, period_end=P1 + 31 * 86400, metadata={})]
    lines += [InvoiceLine(id=f"il_{invoice_id}_t{i}", price_id=price_id, quantity=q, amount_cents=a,
                          period_start=P0, period_end=P1, metadata={}) for i, (q, a) in enumerate(tiers)]
    inv = InvoiceInfo(id=invoice_id, customer="cus_acme1", status="draft", billing_reason="subscription_cycle",
                      total_cents=sum(ln.amount_cents for ln in lines), lines=tuple(lines), card_last4=None,
                      collection_method=collection_method)
    fake_stripe.invoices[invoice_id] = inv
    if days_until_due is not None:
        fake_stripe.days_until_due[invoice_id] = days_until_due
    return inv


def _net30(db, growth):
    growth.plan.collection_method, growth.plan.days_until_due = "send_invoice", 30
    db.commit()


def _sent_row(db, growth, fake_stripe, invoice_id="in_n"):
    _enforce(db)
    _net30(db, growth)
    _tokens(db, growth.customer, 1_030_000)
    _growth_draft(fake_stripe, invoice_id, [(1_000_000, 200), (30_000, 5)], collection_method="send_invoice",
                  days_until_due=30)
    return on_invoice_created(db, fake_stripe, invoice_id=invoice_id, now=NOW)


def test_token_invoice_verified_with_half_up_tiers(db, growth, fake_stripe):
    _enforce(db)
    _tokens(db, growth.customer, 1_030_000)
    fake_stripe.add_draft_invoice("in_t", "cus_acme1", 1_030_000, 205, P0, P1, price_id="price_growth_usage")
    v = on_invoice_created(db, fake_stripe, invoice_id="in_t", now=NOW)
    # 1,000,000 tokens × $0.002/1K = 200¢; 30,000 × $0.0015/1K = 4.5¢ → 5¢ (half up per line, spike T0 Q1)
    assert (v.status, v.expected_amount_cents, v.stripe_amount_cents, v.diff_json) == ("paid", 205, 205, None)
    assert v.collection_method == "charge_automatically"
    names = [n for n, _ in fake_stripe.calls]
    assert "finalize_and_pay" in names and "finalize_and_send" not in names


def test_token_invoice_one_cent_drift_held(db, growth, fake_stripe):
    # 204¢ is what banker's rounding (4.5 → 4) gives: a 1¢ drift from Stripe's amount must hold the invoice.
    _enforce(db)
    _tokens(db, growth.customer, 1_030_000)
    fake_stripe.add_draft_invoice("in_t", "cus_acme1", 1_030_000, 204, P0, P1, price_id="price_growth_usage")
    v = on_invoice_created(db, fake_stripe, invoice_id="in_t", now=NOW)
    assert v.status == "held" and v.diff_json["delta_cents"] == -1
    assert v.diff_json == {"stripe_quantity": 1_030_000, "ledger_quantity": 1_030_000, "delta_minutes": 0,
                           "delta_cents": -1}
    assert not [n for n, _ in fake_stripe.calls if n in ("finalize_and_pay", "finalize_and_send")]
    assert "in_t" in fake_stripe.held


def test_tier_lines_are_summed_and_zero_lines_tolerated(db, growth, fake_stripe):
    # Spike T0 Q1: 1,000,001 tokens → a 1,000,000-token line at 200¢ and a 1-token line at 0¢ (present, amount 0).
    _enforce(db)
    _tokens(db, growth.customer, 1_000_001)
    _growth_draft(fake_stripe, "in_z", [(1_000_000, 200), (1, 0)])
    v = on_invoice_created(db, fake_stripe, invoice_id="in_z", now=NOW)
    assert (v.status, v.stripe_quantity, v.ledger_quantity, v.stripe_amount_cents, v.expected_amount_cents) == (
        "paid", 1_000_001, 1_000_001, 200, 200)
    assert (v.period_start, v.period_end) == (P0, P1)


def test_spike_token_table_verifies(db, growth, fake_stripe):
    # Every row of the spike's live table (Stripe's own amounts) verifies against the ledger.
    _enforce(db)
    for i, (tokens, lines) in enumerate([(1_234_567, [(1_000_000, 200), (234_567, 35)]), (2_500, [(2_500, 1)]),
                                         (3_300, [(3_300, 1)])]):
        db.query(MeterBatch).delete()
        db.commit()
        _tokens(db, growth.customer, tokens)
        _growth_draft(fake_stripe, f"in_s{i}", lines)
        v = on_invoice_created(db, fake_stripe, invoice_id=f"in_s{i}", now=NOW)
        assert (v.status, v.expected_amount_cents) == ("paid", sum(a for _, a in lines)), tokens


def test_each_tier_line_rounds_half_up_not_the_invoice_total(db, growth, fake_stripe):
    # Two half-cent tier lines: Stripe rounds each up (1¢ + 1¢ = 2¢); rounding the exact total (1.0¢) would say 1¢.
    db.get(PricingPlan, (ACME, "growth")).tiers_json = tiers_to_json([Tier(2_500, 2_000), Tier(None, 2_000)])
    db.commit()
    _enforce(db)
    _tokens(db, growth.customer, 5_000)
    _growth_draft(fake_stripe, "in_2", [(2_500, 1), (2_500, 1)])
    assert (on_invoice_created(db, fake_stripe, invoice_id="in_2", now=NOW).expected_amount_cents) == 2
    assert db.get(InvoiceVerification, "in_2").status == "paid"
    _growth_draft(fake_stripe, "in_1", [(5_000, 1)])  # the total rounded once: 1¢ short of Stripe's own rule
    v = on_invoice_created(db, fake_stripe, invoice_id="in_1", now=NOW)
    assert v.status == "held" and v.diff_json["delta_cents"] == -1


def test_send_invoice_plan_finalizes_and_sends_never_pays(db, growth, fake_stripe):
    v = _sent_row(db, growth, fake_stripe)
    names = [n for n, _ in fake_stripe.calls]
    assert "finalize_and_send" in names and "finalize_and_pay" not in names
    assert names.index("hold_invoice") < names.index("finalize_and_send")
    assert (v.status, v.collection_method) == ("sent", "send_invoice")
    assert v.hosted_invoice_url == "https://invoice.stripe.com/i/test_in_n"
    assert v.due_date == fake_stripe.now + 30 * 86400
    assert actions(db, "in_n") == ["invoice.verified", "invoice.sent"]
    sent_audit = db.query(AuditEvent).filter_by(subject_id="in_n", action="invoice.sent").one()
    details = json.loads(sent_audit.details_json)
    assert details["hosted_invoice_url"] == "https://invoice.stripe.com/i/test_in_n"
    assert details["due_date"] == v.due_date and details["status"] == "sent"


def test_sent_invoice_paid_by_event(db, growth, fake_stripe):
    _sent_row(db, growth, fake_stripe)
    mark_paid(db, invoice_id="in_n", card_last4=None)
    v = db.get(InvoiceVerification, "in_n")
    assert v.status == "paid" and v.hosted_invoice_url == "https://invoice.stripe.com/i/test_in_n"
    assert actions(db, "in_n") == ["invoice.verified", "invoice.sent", "invoice.paid"]
    assert "finalize_and_pay" not in [n for n, _ in fake_stripe.calls]


def test_send_invoice_flow_through_the_tenants_pulled_events(db, growth, fake_stripe):
    # Self-serve invoices arrive by the tenant's event pull: invoice.created → verified → sent; invoice.paid → paid.
    _enforce(db)
    _net30(db, growth)
    _tokens(db, growth.customer, 1_030_000)
    _growth_draft(fake_stripe, "in_p", [(1_000_000, 200), (30_000, 5)], collection_method="send_invoice",
                  days_until_due=30)
    created = {"id": "evt_1", "type": "invoice.created", "data": {"object": {"id": "in_p", "customer": "cus_acme1"}}}
    assert process_event(db, fake_stripe, created, now=NOW, tenant_id=ACME) == "verification"
    assert db.get(InvoiceVerification, "in_p").status == "sent"
    finalized = {"id": "evt_2", "type": "invoice.finalized",
                 "data": {"object": {"id": "in_p", "customer": "cus_acme1", "status": "open"}}}
    before = list(fake_stripe.calls)
    assert process_event(db, fake_stripe, finalized, now=NOW, tenant_id=ACME) == "finalized"
    assert fake_stripe.calls == before and db.get(InvoiceVerification, "in_p").status == "sent"
    fake_stripe.invoices["in_p"] = replace(fake_stripe.invoices["in_p"], status="paid")
    paid = {"id": "evt_3", "type": "invoice.paid", "data": {"object": {"id": "in_p", "customer": "cus_acme1"}}}
    assert process_event(db, fake_stripe, paid, now=NOW, tenant_id=ACME) == "paid"
    assert db.get(InvoiceVerification, "in_p").status == "paid"
    assert actions(db, "in_p") == ["invoice.verified", "invoice.sent", "invoice.paid"]


def test_invoice_finalized_is_a_no_op_tag(db, tenant, fake_stripe):
    sent(db, tenant, "lantern", 60_050)
    fake_stripe.add_draft_invoice("in_l", "cus_lantern", 60_050, 610_450, P0, P1)
    on_invoice_created(db, fake_stripe, invoice_id="in_l", now=P1 + 600)
    before, trail = list(fake_stripe.calls), actions(db, "in_l")
    event = {"type": "invoice.finalized", "data": {"object": {"id": "in_l", "customer": "cus_lantern"}}}
    assert handle_event(db, fake_stripe, event, now=P1 + 700) == "finalized"
    assert fake_stripe.calls == before and actions(db, "in_l") == trail
    assert db.get(InvoiceVerification, "in_l").status == "paid"


def _held_net30(db, growth, fake_stripe, invoice_id="in_h"):
    """An enforce-mode net-30 draft MarginPulse holds (Stripe bills 10,000 more tokens than the ledger)."""
    _enforce(db)
    _net30(db, growth)
    _tokens(db, growth.customer, 1_030_000)
    _growth_draft(fake_stripe, invoice_id, [(1_000_000, 200), (40_000, 6)], collection_method="send_invoice",
                  days_until_due=30)
    v = on_invoice_created(db, fake_stripe, invoice_id=invoice_id, now=NOW)
    assert (v.status, v.collection_method) == ("held", "send_invoice")
    return v


def _finalized(invoice_id):
    return {"id": f"evt_fin_{invoice_id}", "type": "invoice.finalized",
            "data": {"object": {"id": invoice_id, "customer": "cus_acme1", "status": "open"}}}


def test_net30_finalized_outside_marginpulse_is_flagged_at_once(db, growth, fake_stripe):
    # Someone finalized the held net-30 draft in the Stripe dashboard: nothing is charged until the customer pays
    # (maybe 30 days), so invoice.finalized is the only early signal. One read, no Stripe write.
    _held_net30(db, growth, fake_stripe)
    fake_stripe.invoices["in_h"] = replace(fake_stripe.invoices["in_h"], status="open")
    before = len(fake_stripe.calls)
    assert process_event(db, fake_stripe, _finalized("in_h"), now=NOW + 60, tenant_id=ACME) == "finalized"
    assert fake_stripe.calls[before:] == [("get_invoice", {"invoice_id": "in_h"})]
    v = db.get(InvoiceVerification, "in_h")
    assert v.status == "held" and v.diff_json["reason"] == "charged outside MarginPulse before verification"
    assert v.diff_json["stripe_status"] == "open"
    assert actions(db, "in_h").count("invoice.charged_unverified") == 1


def test_finalized_echo_of_a_card_or_shadow_row_reads_nothing(db, growth, fake_stripe):
    _enforce(db)
    _tokens(db, growth.customer, 1_030_000)
    _growth_draft(fake_stripe, "in_c", [(1_000_000, 200), (40_000, 6)])  # card plan, held
    assert on_invoice_created(db, fake_stripe, invoice_id="in_c", now=NOW).status == "held"
    db.get(MarginPolicy, ACME).enforcement_mode = "shadow"
    _net30(db, growth)
    _growth_draft(fake_stripe, "in_s", [(1_000_000, 200), (40_000, 6)], collection_method="send_invoice")
    db.add(InvoiceVerification(stripe_invoice_id="in_s", tenant_id=ACME, end_customer_id=growth.customer.id,
                               period_start=P0, period_end=P1, status="waiting", collection_method="send_invoice",
                               first_seen_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc)))
    db.commit()
    before = len(fake_stripe.calls)
    for invoice_id in ("in_c", "in_s"):
        assert process_event(db, fake_stripe, _finalized(invoice_id), now=NOW + 60, tenant_id=ACME) == "finalized"
    assert fake_stripe.calls[before:] == []
    assert db.get(InvoiceVerification, "in_c").status == "held" and db.get(InvoiceVerification, "in_s").status == "waiting"


def test_open_invoice_on_sent_row_changes_nothing(db, growth, fake_stripe):
    v = _sent_row(db, growth, fake_stripe)
    snapshot = (v.status, v.diff_json, v.hosted_invoice_url, v.due_date, v.updated_at)
    assert fake_stripe.invoices["in_n"].status == "open"
    calls = len(fake_stripe.calls)
    v = verify_invoice(db, fake_stripe, invoice_id="in_n", now=NOW + 3600)
    assert (v.status, v.diff_json, v.hosted_invoice_url, v.due_date, v.updated_at) == snapshot
    assert [n for n, _ in fake_stripe.calls[calls:]] == ["get_invoice"]  # a read, never a second send
    assert actions(db, "in_n") == ["invoice.verified", "invoice.sent"]


def test_sent_row_rechecked_after_payment_is_paid(db, growth, fake_stripe):
    # A missed invoice.paid event: the Recheck action reads Stripe's truth and moves sent → paid.
    _sent_row(db, growth, fake_stripe)
    fake_stripe.invoices["in_n"] = replace(fake_stripe.invoices["in_n"], status="paid")
    assert verify_invoice(db, fake_stripe, invoice_id="in_n", now=NOW + 3600).status == "paid"


def test_send_failure_stays_verified_then_redrive_sends(db, growth, fake_stripe):
    _enforce(db)
    _net30(db, growth)
    _tokens(db, growth.customer, 1_030_000)
    _growth_draft(fake_stripe, "in_n", [(1_000_000, 200), (30_000, 5)], collection_method="send_invoice",
                  days_until_due=30)
    fake_stripe.fail_next["finalize_and_send"] = RuntimeError("Stripe is down")
    with pytest.raises(RuntimeError):
        on_invoice_created(db, fake_stripe, invoice_id="in_n", now=NOW)
    db.expire_all()
    v = db.get(InvoiceVerification, "in_n")
    assert v.status == "verified" and v.diff_json["last_error"] == "Stripe is down"
    assert redrive_due(db, now=NOW + 10, tenant_id=ACME) == ["in_n"]
    v = verify_invoice(db, fake_stripe, invoice_id="in_n", now=NOW + 60)
    assert v.status == "sent" and "last_error" not in (v.diff_json or {})
    assert [n for n, _ in fake_stripe.calls].count("finalize_and_send") == 2
    assert "finalize_and_pay" not in [n for n, _ in fake_stripe.calls]


def test_send_failure_after_a_concurrent_send_keeps_the_row_sent(db, growth, fake_stripe):
    # Another attempt (worker redrive vs Recheck) sent the invoice and committed `sent` while this one failed.
    from sqlalchemy import update
    _enforce(db)
    _net30(db, growth)
    _tokens(db, growth.customer, 1_030_000)
    _growth_draft(fake_stripe, "in_n", [(1_000_000, 200), (30_000, 5)], collection_method="send_invoice")

    def raced(invoice_id):
        fake_stripe.calls.append(("finalize_and_send", {"invoice_id": invoice_id}))
        db.execute(update(InvoiceVerification).where(InvoiceVerification.stripe_invoice_id == invoice_id)
                   .values(status="sent"))
        db.commit()
        raise RuntimeError("idempotency key in use")

    fake_stripe.finalize_and_send = raced
    v = on_invoice_created(db, fake_stripe, invoice_id="in_n", now=NOW)
    assert v.status == "sent" and "last_error" not in (v.diff_json or {})
    assert "invoice.finalize_failed" not in actions(db, "in_n")


def test_released_send_invoice_is_sent_not_paid(db, growth, fake_stripe):
    _enforce(db)
    _net30(db, growth)
    _tokens(db, growth.customer, 1_030_000)
    _growth_draft(fake_stripe, "in_n", [(1_000_000, 200), (40_000, 6)], collection_method="send_invoice",
                  days_until_due=30)
    assert on_invoice_created(db, fake_stripe, invoice_id="in_n", now=NOW).status == "held"
    v = release_invoice(db, fake_stripe, principal=ACME_FINANCE, invoice_id="in_n", reason="Customer approved overage")
    assert v.status == "sent" and v.hosted_invoice_url == "https://invoice.stripe.com/i/test_in_n"
    assert v.diff_json["release_reason"] == "Customer approved overage"
    assert "finalize_and_pay" not in [n for n, _ in fake_stripe.calls]
    assert actions(db, "in_n") == ["invoice.held", "invoice.released", "invoice.sent"]


def test_previous_price_invoice_still_verified(db, growth, fake_stripe):
    # The plan was edited (v2: other tiers, new prices); this customer's subscription still bills the archived v1 price.
    plan = db.get(PricingPlan, (ACME, "growth"))
    plan.previous_prices = [{"version": 1, "metered_price_id": "price_growth_usage_v1",
                             "platform_price_id": "price_growth_fee_v1", "tiers": plan.tiers_json,
                             "platform_fee_cents": 1000}]
    plan.tiers_json = tiers_to_json([Tier(2_000_000, 1_800), Tier(None, 1_200)])
    plan.stripe_metered_price_id, plan.version = "price_growth_usage_v2", 2
    db.commit()
    _enforce(db)
    _tokens(db, growth.customer, 1_030_000)
    _growth_draft(fake_stripe, "in_v1", [(1_000_000, 200), (30_000, 5)], price_id="price_growth_usage_v1")
    v = on_invoice_created(db, fake_stripe, invoice_id="in_v1", now=NOW)
    assert (v.status, v.expected_amount_cents) == ("paid", 205)  # v1 tiers; v2 would price 1,030,000 at 185¢


def test_current_price_uses_current_tiers_after_an_edit(db, growth, fake_stripe):
    plan = db.get(PricingPlan, (ACME, "growth"))
    plan.previous_prices = [{"version": 1, "metered_price_id": "price_growth_usage_v1", "tiers": plan.tiers_json}]
    plan.tiers_json = tiers_to_json([Tier(2_000_000, 1_800), Tier(None, 1_200)])
    plan.stripe_metered_price_id = "price_growth_usage_v2"
    db.commit()
    _enforce(db)
    _tokens(db, growth.customer, 1_030_000)
    _growth_draft(fake_stripe, "in_v2", [(1_030_000, 185)], price_id="price_growth_usage_v2")
    assert on_invoice_created(db, fake_stripe, invoice_id="in_v2", now=NOW).status == "paid"


def test_previous_price_without_tiers_holds(db, growth, fake_stripe):
    # An earlier version recorded without tiers can't price the ledger: fail closed.
    db.get(PricingPlan, (ACME, "growth")).previous_prices = [{"version": 1, "metered_price_id": "price_old"}]
    db.commit()
    _enforce(db)
    _tokens(db, growth.customer, 1_030_000)
    _growth_draft(fake_stripe, "in_o", [(1_000_000, 200), (30_000, 5)], price_id="price_old")
    v = on_invoice_created(db, fake_stripe, invoice_id="in_o", now=NOW)
    assert v.status == "held" and v.diff_json == {"reason": "plan tiers cannot price the ledger quantity"}


@pytest.mark.parametrize("stripe_tokens, stripe_cents, needed, description", [
    (1_040_000, 206, -1, "Correction: 10,000 unverified tokens removed (MarginPulse)"),
    (1_020_000, 203, 2, "Correction: 10,000 unbilled tokens added (MarginPulse)"),
])
def test_token_corrections_name_the_unit(db, growth, fake_stripe, stripe_tokens, stripe_cents, needed, description):
    _enforce(db)
    _tokens(db, growth.customer, 1_030_000)  # the ledger prices 1,030,000 tokens at 205¢
    fake_stripe.add_draft_invoice("in_t", "cus_acme1", stripe_tokens, stripe_cents, P0, P1,
                                  price_id="price_growth_usage")
    assert on_invoice_created(db, fake_stripe, invoice_id="in_t", now=NOW).status == "held"
    v = apply_correction(db, fake_stripe, principal=ACME_FINANCE, invoice_id="in_t", now=NOW + 300)
    item = kwargs_of(fake_stripe, "add_invoice_item")
    assert (item["amount_cents"], item["description"]) == (needed, description)
    assert v.status == "paid"


def test_custom_unit_correction_uses_its_plural(db, growth, fake_stripe):
    tenant_row = db.get(Tenant, ACME)
    tenant_row.usage_unit, tenant_row.unit_label = "custom", "page"
    db.get(PricingPlan, (ACME, "growth")).tiers_json = tiers_to_json([Tier(None, 10_000)])  # 1¢ per page
    db.commit()
    _enforce(db)
    _tokens(db, growth.customer, 100)
    fake_stripe.add_draft_invoice("in_c", "cus_acme1", 120, 120, P0, P1, price_id="price_growth_usage")
    assert on_invoice_created(db, fake_stripe, invoice_id="in_c", now=NOW).status == "held"
    apply_correction(db, fake_stripe, principal=ACME_FINANCE, invoice_id="in_c", now=NOW + 300)
    assert kwargs_of(fake_stripe, "add_invoice_item")["description"] == \
        "Correction: 20 unverified pages removed (MarginPulse)"


def test_one_unit_correction_is_singular(db, growth, fake_stripe):
    tenant_row = db.get(Tenant, ACME)
    tenant_row.usage_unit, tenant_row.unit_label = "custom", "page"
    db.get(PricingPlan, (ACME, "growth")).tiers_json = tiers_to_json([Tier(None, 10_000)])  # 1¢ per page
    db.commit()
    _enforce(db)
    _tokens(db, growth.customer, 100)
    fake_stripe.add_draft_invoice("in_c", "cus_acme1", 101, 101, P0, P1, price_id="price_growth_usage")
    assert on_invoice_created(db, fake_stripe, invoice_id="in_c", now=NOW).status == "held"
    apply_correction(db, fake_stripe, principal=ACME_FINANCE, invoice_id="in_c", now=NOW + 300)
    assert kwargs_of(fake_stripe, "add_invoice_item")["description"] == \
        "Correction: 1 unverified page removed (MarginPulse)"


def test_non_minute_amount_only_correction_names_the_usage_ledger(db, growth, fake_stripe):
    _enforce(db)
    _tokens(db, growth.customer, 1_030_000)  # the ledger prices 1,030,000 tokens at 205¢
    fake_stripe.add_draft_invoice("in_t", "cus_acme1", 1_030_000, 208, P0, P1, price_id="price_growth_usage")
    assert on_invoice_created(db, fake_stripe, invoice_id="in_t", now=NOW).status == "held"
    apply_correction(db, fake_stripe, principal=ACME_FINANCE, invoice_id="in_t", now=NOW + 300)
    item = kwargs_of(fake_stripe, "add_invoice_item")
    assert (item["amount_cents"], item["description"]) == (
        -3, "Correction: amount adjusted to match the usage ledger (MarginPulse)")


def test_redrive_skips_sent_rows(db, selfserve):
    long_ago = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for invoice_id, status in (("in_sent", "sent"), ("in_verified", "verified")):
        db.add(InvoiceVerification(
            stripe_invoice_id=invoice_id, tenant_id=ACME, end_customer_id=selfserve.customer.id, period_start=P0,
            period_end=P1, status=status, collection_method="send_invoice", diff_json={"last_error": "timeout"},
            hosted_invoice_url="https://invoice.stripe.com/i/test_x" if status == "sent" else None,
            first_seen_at=long_ago, updated_at=long_ago))
    db.commit()
    assert redrive_due(db, now=NOW, tenant_id=ACME) == ["in_verified"]
    assert redrive_due(db, now=NOW) == ["in_verified"]


def test_invoice_list_carries_unit_and_collection_fields(api, db, growth, fake_stripe):
    _sent_row(db, growth, fake_stripe)
    assert api.login("finance@acme.example").status_code == 200
    body = api.get("/api/v1/invoices").json()
    assert body["unit"] == {"unit": "tokens", "per": 1000, "singular": "token", "plural": "tokens",
                            "price_suffix": "/1K tokens"}
    item = body["items"][0]
    assert (item["status"], item["collection_method"], item["hosted_invoice_url"], item["due_date"]) == (
        "sent", "send_invoice", "https://invoice.stripe.com/i/test_in_n", fake_stripe.now + 30 * 86400)


def test_aurva_invoice_list_unit_is_minutes_and_card(api, db, tenant, fake_stripe):
    sent(db, tenant, "lantern", 60_050)
    fake_stripe.add_draft_invoice("in_l", "cus_lantern", 60_050, 610_450, P0, P1)
    on_invoice_created(db, fake_stripe, invoice_id="in_l", now=P1 + 600)
    api.login("finance@aurva.example")
    body = api.get("/api/v1/invoices").json()
    assert body["unit"]["unit"] == "minutes" and body["unit"]["per"] == 1 and body["held_count"] == 0
    item = body["items"][0]
    assert (item["status"], item["collection_method"], item["hosted_invoice_url"], item["due_date"]) == (
        "paid", "charge_automatically", None, None)


def test_migration_0010_backfills_existing_rows_as_card_invoices(tmp_path, monkeypatch):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, inspect, text

    url = f"sqlite:///{tmp_path/'inv.db'}"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    monkeypatch.setattr("app.config.settings.database_url", url)
    engine = create_engine(url)
    command.upgrade(cfg, "0009_usage_ledger")
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO end_customers (id, tenant_id, external_ref, name, country, plan_key, "
                          "stripe_customer_id, stripe_subscription_id, period_start, period_end, created_at) VALUES "
                          "('ec1', 'aurva', 'cc_bluefin', 'Bluefin Health', 'US', 'standard', 'cus_bluefin', "
                          "'sub_bluefin', 1, 2, '2026-12-10')"))
        conn.execute(text("INSERT INTO invoice_verifications (stripe_invoice_id, tenant_id, end_customer_id, "
                          "period_start, period_end, status, first_seen_at, updated_at) VALUES "
                          "('in_b', 'aurva', 'ec1', 1, 2, 'paid', '2026-12-10', '2026-12-10')"))
    command.upgrade(cfg, "0010_invoice_collection")
    with engine.connect() as conn:
        row = conn.execute(text("SELECT status, collection_method, hosted_invoice_url, due_date "
                                "FROM invoice_verifications")).one()
    assert tuple(row) == ("paid", "charge_automatically", None, None)
    new = {"collection_method", "hosted_invoice_url", "due_date"}
    assert new <= {c["name"] for c in inspect(engine).get_columns("invoice_verifications")}
    command.downgrade(cfg, "0009_usage_ledger")
    assert not new & {c["name"] for c in inspect(engine).get_columns("invoice_verifications")}
    with engine.connect() as conn:
        assert conn.execute(text("SELECT status FROM invoice_verifications")).scalar_one() == "paid"
    command.upgrade(cfg, "head")
    engine.dispose()


# --- Task 17 (A): verified footer ----------------------------------------------------------------------------

from app.models import ChainHead  # noqa: E402

HEAD = "ab12cd34" + "0" * 56
FOOTER = f"Verified against the usage ledger by MarginPulse · ledger #{HEAD[:8]} · 10 events"


def _head(db, tenant_id="aurva"):
    db.add(ChainHead(tenant_id=tenant_id, chain="calls", last_hash=HEAD, length=10))
    db.commit()


def test_verified_invoice_gets_footer_before_finalize(db, tenant, fake_stripe):
    _head(db)
    sent(db, tenant, "bluefin", 40_120)
    fake_stripe.add_draft_invoice("in_b", "cus_bluefin", 40_120, 421_200, P0, P1)
    v = on_invoice_created(db, fake_stripe, invoice_id="in_b", now=P1 + 600)
    names = [m for m, _ in fake_stripe.calls]
    assert names.index("set_invoice_footer") < names.index("finalize_and_pay")
    kw = kwargs_of(fake_stripe, "set_invoice_footer")
    assert kw["footer"] == FOOTER
    assert kw["custom_fields"] == [{"name": "Usage verified", "value": "MarginPulse"}]
    assert v.footer_text == FOOTER


def test_released_invoice_footer_names_the_company_not_actor_or_reason(db, tenant, fake_stripe, finance_principal):
    # Ruling S-10: the footer is customer-visible; the internal reason and the admin's email stay in the audit.
    _head(db)
    held_bluefin(db, tenant, fake_stripe)
    reason = "Customer threatened to churn\n\nship it anyway"
    v = release_invoice(db, fake_stripe, principal=finance_principal, invoice_id="in_b", reason=reason)
    kw = kwargs_of(fake_stripe, "set_invoice_footer")
    assert kw["footer"] == "Usage reviewed and released by Aurva Voice via MarginPulse."
    assert kw["custom_fields"] == []
    assert v.footer_text == kw["footer"]
    assert "churn" not in kw["footer"] and "finance@" not in kw["footer"]
    released = db.query(AuditEvent).filter_by(subject_id="in_b", action="invoice.released").one()
    assert released.actor == "finance@aurva.example" and json.loads(released.details_json)["reason"] == reason


def test_released_footer_puts_the_company_name_on_one_line_within_300_chars(db, tenant, fake_stripe,
                                                                            finance_principal):
    db.get(Tenant, "aurva").name = "Aurva\n\tVoice   " + "x" * 400
    db.commit()
    held_bluefin(db, tenant, fake_stripe)
    release_invoice(db, fake_stripe, principal=finance_principal, invoice_id="in_b",
                    reason="Customer confirmed the extra minutes")
    footer = kwargs_of(fake_stripe, "set_invoice_footer")["footer"]
    assert footer.startswith("Usage reviewed and released by Aurva Voice xxx")
    assert footer.endswith(" via MarginPulse.")
    assert "\n" not in footer and "\t" not in footer and len(footer) <= 300


def test_footer_failure_does_not_block_charge(db, tenant, fake_stripe):
    sent(db, tenant, "bluefin", 40_120)
    fake_stripe.add_draft_invoice("in_b", "cus_bluefin", 40_120, 421_200, P0, P1)
    fake_stripe.fail_next["set_invoice_footer"] = RuntimeError("footer boom")
    v = on_invoice_created(db, fake_stripe, invoice_id="in_b", now=P1 + 600)
    assert v.status == "paid" and v.footer_text is None
    assert "invoice.footer_failed" in actions(db, "in_b")


def test_shadow_mode_never_sets_footer(db, tenant, fake_stripe):
    db.get(MarginPolicy, "aurva").enforcement_mode = "shadow"; db.commit()
    sent(db, tenant, "bluefin", 40_120)
    fake_stripe.add_draft_invoice("in_b", "cus_bluefin", 40_120, 421_200, P0, P1)
    on_invoice_created(db, fake_stripe, invoice_id="in_b", now=P1 + 600)
    assert not any(n == "set_invoice_footer" for n, _ in fake_stripe.calls)


def test_send_invoice_footer_before_send(db, growth, fake_stripe):
    _enforce(db)
    _net30(db, growth)
    _tokens(db, growth.customer, 1_030_000)
    _growth_draft(fake_stripe, "in_s", [(1_000_000, 200), (30_000, 5)], collection_method="send_invoice",
                  days_until_due=30)
    v = on_invoice_created(db, fake_stripe, invoice_id="in_s", now=NOW)
    names = [m for m, _ in fake_stripe.calls]
    assert v.status == "sent", v.diff_json
    assert names.index("set_invoice_footer") < names.index("finalize_and_send")
    assert kwargs_of(fake_stripe, "set_invoice_footer")["footer"].startswith("Verified against the usage ledger")


def test_invoice_list_footer_fields(api, tenant, db, fake_stripe):
    _head(db)
    sent(db, tenant, "bluefin", 40_120)
    fake_stripe.add_draft_invoice("in_ok", "cus_bluefin", 40_120, 421_200, P0, P1)
    on_invoice_created(db, fake_stripe, invoice_id="in_ok", now=P1 + 600)
    sent(db, tenant, "lantern", 40_120)
    fake_stripe.add_draft_invoice("in_held", "cus_lantern", 40_140, 421_400, P0, P1)
    on_invoice_created(db, fake_stripe, invoice_id="in_held", now=P1 + 600)
    api.login("finance@aurva.example")
    items = {i["stripe_invoice_id"]: i for i in api.get("/api/v1/invoices").json()["items"]}
    assert items["in_ok"]["footer_text"] == FOOTER
    assert items["in_held"]["footer_text"] is None
    assert items["in_held"]["footer_preview"].startswith("Verified against the usage ledger")
