from dataclasses import replace

import pytest

from app.deps import Principal
from app.models import AuditEvent, InvoiceVerification, MarginPolicy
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
