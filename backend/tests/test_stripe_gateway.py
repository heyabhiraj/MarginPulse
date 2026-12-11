"""LiveStripeGateway against a mocked `stripe.StripeClient` — offline; shapes follow docs/spike-notes.md."""

from unittest.mock import MagicMock

import pytest
import stripe
from fastapi import HTTPException

from app import stripe_gateway
from app.config import settings
from app.deps import Principal
from app.gateways import get_gateway
from app.stripe_gateway import DuplicateMeterEvent, InvoiceLine, LiveStripeGateway


@pytest.fixture()
def client(monkeypatch):
    mock = MagicMock(name="StripeClient()")
    ctor = MagicMock(name="StripeClient", return_value=mock)
    monkeypatch.setattr(stripe, "StripeClient", ctor)
    mock.ctor = ctor
    return mock


@pytest.fixture()
def gw(client):
    return LiveStripeGateway("sk_test_123", "2025-11-17.clover")


def _usage_line(**over):
    line = {"id": "il_usage", "amount": 1440, "quantity": 120, "metadata": {},
            "period": {"start": 1796836020, "end": 1799514420},
            "pricing": {"type": "price_details", "unit_amount_decimal": "12",
                        "price_details": {"price": "price_std", "product": "prod_1"}},
            "parent": {"type": "subscription_item_details",
                       "subscription_item_details": {"subscription_item": "si_1", "proration": False}}}
    return {**line, **over}


def _invoice(status="draft", lines=None):
    lines = lines if lines is not None else [
        _usage_line(),
        {"id": "il_fee", "amount": 50000, "quantity": 1, "metadata": {},
         "period": {"start": 1799514421, "end": 1802192821},
         "pricing": {"type": "price_details", "price_details": {"price": "price_platform", "product": "prod_2"}}},
        {"id": "il_credit", "amount": -100, "quantity": 1, "metadata": {"marginpulse_verification": "in_1"},
         "period": {"start": 1799514000, "end": 1799514000}, "pricing": None,
         "parent": {"type": "invoice_item_details", "invoice_item_details": {"invoice_item": "ii_1"}}},
    ]
    return {"id": "in_1", "customer": "cus_1", "status": status, "billing_reason": "subscription_cycle",
            "total": 51340, "lines": {"data": lines, "has_more": False}}


def test_client_is_pinned_to_the_configured_api_version(client, gw):
    client.ctor.assert_called_once_with("sk_test_123", stripe_version="2025-11-17.clover")


def test_empty_api_version_uses_the_sdk_default(client):
    LiveStripeGateway("sk_test_123", "")
    client.ctor.assert_called_once_with("sk_test_123", stripe_version=None)


def test_send_meter_event_params(client, gw):
    gw.send_meter_event(event_name="voice_minutes", stripe_customer_id="cus_1", value=120,
                        identifier="mpb_abc", timestamp=1796836100)
    client.v1.billing.meter_events.create.assert_called_once_with({
        "event_name": "voice_minutes",
        "payload": {"stripe_customer_id": "cus_1", "value": "120"},
        "identifier": "mpb_abc",
        "timestamp": 1796836100,
    })


def test_duplicate_identifier_raises_duplicate_meter_event(client, gw):
    client.v1.billing.meter_events.create.side_effect = stripe.InvalidRequestError(
        "An event already exists with identifier mpb_abc", None)
    with pytest.raises(DuplicateMeterEvent):
        gw.send_meter_event(event_name="voice_minutes", stripe_customer_id="cus_1", value=1,
                            identifier="mpb_abc", timestamp=1)


def test_other_invalid_request_errors_propagate(client, gw):
    client.v1.billing.meter_events.create.side_effect = stripe.InvalidRequestError("No such customer", "payload")
    with pytest.raises(stripe.InvalidRequestError):
        gw.send_meter_event(event_name="voice_minutes", stripe_customer_id="cus_x", value=1,
                            identifier="mpb_abc", timestamp=1)


def test_meter_event_total_sums_summaries_over_a_minute_aligned_window(client, gw):
    client.v1.billing.meters.event_summaries.list.return_value = {
        "data": [{"aggregated_value": 100.0}, {"aggregated_value": 20.0}]}
    total = gw.meter_event_total(meter_id="mtr_1", stripe_customer_id="cus_1", start=1000, end=1100)
    assert total == 120 and isinstance(total, int)
    client.v1.billing.meters.event_summaries.list.assert_called_once_with(
        "mtr_1", {"customer": "cus_1", "start_time": 960, "end_time": 1140})


def test_get_invoice_parses_basil_line_shapes(client, gw):
    client.v1.invoices.retrieve.return_value = _invoice()
    inv = gw.get_invoice("in_1")
    client.v1.invoices.retrieve.assert_called_once_with("in_1")
    assert (inv.id, inv.customer, inv.status, inv.billing_reason, inv.total_cents, inv.card_last4) == (
        "in_1", "cus_1", "draft", "subscription_cycle", 51340, None)
    usage, fee, credit = inv.lines
    assert usage == InvoiceLine(id="il_usage", price_id="price_std", quantity=120, amount_cents=1440,
                                period_start=1796836020, period_end=1799514420, metadata={})
    # per-line periods differ: the licensed line is billed for the NEXT period
    assert (fee.price_id, fee.period_start, fee.period_end) == ("price_platform", 1799514421, 1802192821)
    assert (credit.price_id, credit.amount_cents, credit.metadata) == (None, -100, {"marginpulse_verification": "in_1"})
    client.v1.invoice_payments.list.assert_not_called()  # last4 only looked up for paid invoices


def test_get_invoice_reads_card_last4_through_invoice_payments(client, gw):
    client.v1.invoices.retrieve.return_value = _invoice(status="paid")
    client.v1.invoice_payments.list.return_value = {"data": [
        {"status": "paid", "payment": {"type": "payment_intent",
                                       "payment_intent": {"id": "pi_1", "latest_charge": "ch_1"}}}]}
    client.v1.charges.retrieve.return_value = {"payment_method_details": {"card": {"last4": "4242"}}}
    assert gw.get_invoice("in_1").card_last4 == "4242"
    client.v1.invoice_payments.list.assert_called_once_with(
        {"invoice": "in_1", "expand": ["data.payment.payment_intent"]})
    client.v1.charges.retrieve.assert_called_once_with("ch_1")


def test_card_last4_is_none_when_unavailable(client, gw):
    client.v1.invoices.retrieve.return_value = _invoice(status="paid")
    client.v1.invoice_payments.list.side_effect = stripe.PermissionError("restricted key")
    assert gw.get_invoice("in_1").card_last4 is None


def test_get_subscription_uses_the_metered_item_period(client, gw):
    client.v1.subscriptions.retrieve.return_value = {
        "id": "sub_1", "customer": "cus_1", "status": "active", "test_clock": "clock_1",
        "items": {"data": [
            {"price": {"id": "price_platform", "recurring": {"usage_type": "licensed"}},
             "current_period_start": 1796836021, "current_period_end": 1799514421},
            {"price": {"id": "price_std", "recurring": {"usage_type": "metered"}},
             "current_period_start": 1796836020, "current_period_end": 1799514420},
        ]}}
    sub = gw.get_subscription("sub_1")
    client.v1.subscriptions.retrieve.assert_called_once_with("sub_1")
    assert (sub.id, sub.customer, sub.status, sub.price_ids, sub.period_start, sub.period_end, sub.test_clock) == (
        "sub_1", "cus_1", "active", ("price_platform", "price_std"), 1796836020, 1799514420, "clock_1")


def test_get_subscription_falls_back_to_the_first_item(client, gw):
    client.v1.subscriptions.retrieve.return_value = {
        "id": "sub_1", "customer": {"id": "cus_1"}, "status": "active", "test_clock": None,
        "items": {"data": [{"price": {"id": "price_platform", "recurring": {"usage_type": "licensed"}},
                            "current_period_start": 10, "current_period_end": 20}]}}
    sub = gw.get_subscription("sub_1")
    assert (sub.customer, sub.period_start, sub.period_end, sub.test_clock) == ("cus_1", 10, 20, None)


def test_finalize_and_pay_skips_finalize_when_already_open(client, gw):
    client.v1.invoices.retrieve.side_effect = [_invoice(status="open"), _invoice(status="paid")]
    client.v1.invoice_payments.list.return_value = {"data": []}
    inv = gw.finalize_and_pay("in_1")
    client.v1.invoices.finalize_invoice.assert_not_called()
    client.v1.invoices.pay.assert_called_once_with("in_1")
    assert inv.status == "paid"


def test_finalize_and_pay_finalizes_a_draft_without_auto_advance(client, gw):
    client.v1.invoices.retrieve.side_effect = [_invoice(status="draft"), _invoice(status="paid")]
    client.v1.invoices.finalize_invoice.return_value = {"id": "in_1", "status": "open"}
    client.v1.invoice_payments.list.return_value = {"data": []}
    gw.finalize_and_pay("in_1")
    client.v1.invoices.finalize_invoice.assert_called_once_with("in_1", {"auto_advance": False})
    client.v1.invoices.pay.assert_called_once_with("in_1")


def test_finalize_and_pay_does_not_pay_twice(client, gw):
    client.v1.invoices.retrieve.side_effect = [_invoice(status="paid"), _invoice(status="paid")]
    client.v1.invoice_payments.list.return_value = {"data": []}
    gw.finalize_and_pay("in_1")
    client.v1.invoices.finalize_invoice.assert_not_called()
    client.v1.invoices.pay.assert_not_called()


def _sent_invoice(status="open", **over):
    return {**_invoice(status=status), "collection_method": "send_invoice", "due_date": 1802106421,
            "hosted_invoice_url": "https://invoice.stripe.com/i/acct_1/test_abc", **over}


def test_get_invoice_reads_collection_fields(client, gw):
    client.v1.invoices.retrieve.return_value = _sent_invoice()
    inv = gw.get_invoice("in_1")
    assert (inv.collection_method, inv.hosted_invoice_url, inv.due_date) == (
        "send_invoice", "https://invoice.stripe.com/i/acct_1/test_abc", 1802106421)


def test_get_invoice_collection_defaults_for_card_invoices(client, gw):
    client.v1.invoices.retrieve.return_value = {**_invoice(), "collection_method": "charge_automatically",
                                                "hosted_invoice_url": None, "due_date": None}
    inv = gw.get_invoice("in_1")
    assert (inv.collection_method, inv.hosted_invoice_url, inv.due_date) == ("charge_automatically", None, None)


def test_finalize_and_send_finalizes_a_draft_then_sends_and_never_pays(client, gw):
    client.v1.invoices.retrieve.side_effect = [_sent_invoice(status="draft", hosted_invoice_url=None), _sent_invoice()]
    client.v1.invoices.finalize_invoice.return_value = {"id": "in_1", "status": "open"}
    inv = gw.finalize_and_send("in_1")
    client.v1.invoices.finalize_invoice.assert_called_once_with("in_1", {"auto_advance": False})
    client.v1.invoices.send_invoice.assert_called_once_with("in_1", {}, {"idempotency_key": "mp-send-in_1"})
    client.v1.invoices.pay.assert_not_called()
    assert (inv.status, inv.hosted_invoice_url) == ("open", "https://invoice.stripe.com/i/acct_1/test_abc")


def test_finalize_and_send_retry_on_an_open_invoice_only_sends(client, gw):
    client.v1.invoices.retrieve.side_effect = [_sent_invoice(), _sent_invoice()]
    gw.finalize_and_send("in_1")
    client.v1.invoices.finalize_invoice.assert_not_called()
    client.v1.invoices.send_invoice.assert_called_once_with("in_1", {}, {"idempotency_key": "mp-send-in_1"})
    client.v1.invoices.pay.assert_not_called()


def test_finalize_and_send_never_sends_a_paid_invoice(client, gw):
    # A $0 invoice (or one covered by credit) is `paid` as soon as it is finalized: nothing to send.
    client.v1.invoices.retrieve.side_effect = [_sent_invoice(status="draft"), _sent_invoice(status="paid")]
    client.v1.invoices.finalize_invoice.return_value = {"id": "in_1", "status": "paid"}
    client.v1.invoice_payments.list.return_value = {"data": []}
    assert gw.finalize_and_send("in_1").status == "paid"
    client.v1.invoices.send_invoice.assert_not_called()
    client.v1.invoices.pay.assert_not_called()


def test_hold_and_invoice_item(client, gw):
    client.v1.invoice_items.create.return_value = {"id": "ii_9"}
    gw.hold_invoice("in_1")
    client.v1.invoices.update.assert_called_once_with("in_1", {"auto_advance": False})
    item = gw.add_invoice_item(customer="cus_1", invoice_id="in_1", amount_cents=-100, description="Correction",
                               metadata={"marginpulse_verification": "in_1"}, idempotency_key="in_1:0:-100")
    assert item == "ii_9"
    client.v1.invoice_items.create.assert_called_once_with({
        "customer": "cus_1", "invoice": "in_1", "amount": -100, "currency": "usd", "description": "Correction",
        "metadata": {"marginpulse_verification": "in_1"}}, {"idempotency_key": "mp-correction-in_1:0:-100"})


def test_create_customer_sends_name_and_address_and_attaches_the_card(client, gw):
    client.v1.customers.create.return_value = {"id": "cus_9"}
    client.v1.payment_methods.attach.return_value = {"id": "pm_9"}
    address = {"line1": "510 Townsend St", "city": "San Francisco", "state": "CA", "postal_code": "94103",
               "country": "US"}
    cid = gw.create_customer(name="Bluefin Health", email=None, metadata={"external_ref": "cc_bluefin"},
                             test_clock="clock_1", payment_method="pm_card_visa", address=address)
    assert cid == "cus_9"
    client.v1.customers.create.assert_called_once_with({
        "name": "Bluefin Health", "metadata": {"external_ref": "cc_bluefin"}, "address": address,
        "test_clock": "clock_1"})
    client.v1.payment_methods.attach.assert_called_once_with("pm_card_visa", {"customer": "cus_9"})
    client.v1.customers.update.assert_called_once_with(
        "cus_9", {"invoice_settings": {"default_payment_method": "pm_9"}})


def test_create_subscription_charges_off_session_with_the_customer_card(client, gw):
    client.v1.customers.retrieve.return_value = {"id": "cus_9", "invoice_settings": {"default_payment_method": "pm_9"}}
    client.v1.subscriptions.create.return_value = {
        "id": "sub_9", "customer": "cus_9", "status": "active", "test_clock": "clock_1",
        "items": {"data": [
            {"price": {"id": "price_platform", "recurring": {"usage_type": "licensed"}},
             "current_period_start": 1, "current_period_end": 2},
            {"price": {"id": "price_std", "recurring": {"usage_type": "metered"}},
             "current_period_start": 1, "current_period_end": 2}]}}
    sub = gw.create_subscription(customer="cus_9", price_ids=["price_platform", "price_std"],
                                 metered_price_ids=["price_std"], metadata={"tenant_id": "aurva"})
    client.v1.subscriptions.create.assert_called_once_with({
        "customer": "cus_9",
        "items": [{"price": "price_platform", "quantity": 1}, {"price": "price_std"}],
        "metadata": {"tenant_id": "aurva"},
        "default_payment_method": "pm_9",
        "off_session": True,
    })
    assert sub.id == "sub_9" and sub.price_ids == ("price_platform", "price_std")


def test_customer_now_uses_the_test_clock(client, gw, monkeypatch):
    client.v1.customers.retrieve.return_value = {"id": "cus_1", "test_clock": "clock_1"}
    client.v1.test_helpers.test_clocks.retrieve.return_value = {"id": "clock_1", "frozen_time": 1796836021}
    assert gw.customer_now("cus_1") == 1796836021
    client.v1.customers.retrieve.return_value = {"id": "cus_2", "test_clock": None}
    monkeypatch.setattr(stripe_gateway.time, "time", lambda: 1234.9)
    assert gw.customer_now("cus_2") == 1234


SEEDED = Principal("aurva", "user", "finance@aurva.example", "finance_admin")


def test_get_gateway_requires_a_key(db, monkeypatch):
    monkeypatch.setattr(settings, "stripe_secret_key", None)
    with pytest.raises(HTTPException) as err:
        get_gateway(principal=SEEDED, db=db)
    assert err.value.status_code == 503 and err.value.detail == "Stripe is not configured"


def test_get_gateway_returns_a_live_gateway(client, db, monkeypatch):
    stripe_gateway._live_gateway.cache_clear()
    monkeypatch.setattr(settings, "stripe_secret_key", "sk_test_456")
    monkeypatch.setattr(settings, "stripe_api_version", "2025-11-17.clover")
    try:
        assert isinstance(get_gateway(principal=SEEDED, db=db), LiveStripeGateway)
        client.ctor.assert_called_once_with("sk_test_456", stripe_version="2025-11-17.clover")
    finally:
        stripe_gateway._live_gateway.cache_clear()


def test_build_gateway_gives_each_key_its_own_client(client, monkeypatch):
    stripe_gateway._live_gateway.cache_clear()
    monkeypatch.setattr(settings, "stripe_api_version", "2025-11-17.clover")
    try:
        a, b = stripe_gateway.build_gateway("sk_test_A"), stripe_gateway.build_gateway("sk_test_B")
        assert a is not b and stripe_gateway.build_gateway("sk_test_A") is a
        assert [c.args for c in client.ctor.call_args_list] == [("sk_test_A",), ("sk_test_B",)]
        assert {c.kwargs["stripe_version"] for c in client.ctor.call_args_list} == {"2025-11-17.clover"}
    finally:
        stripe_gateway._live_gateway.cache_clear()


def test_ensure_price_creates_a_graduated_metered_price_on_the_meter(client, gw):
    client.v1.prices.list.return_value = {"data": []}
    client.v1.billing.meters.list.return_value = {"data": [{"id": "mtr_1", "event_name": "voice_minutes"}]}
    client.v1.prices.create.return_value = {"id": "price_new"}
    spec = {"type": "metered", "meter_event_name": "voice_minutes", "interval": "month",
            "tiers": [{"up_to": 10000, "unit_amount_decimal": "12"}, {"up_to": None, "unit_amount_decimal": "9"}]}
    assert gw.ensure_price(lookup_key="mp_minutes_standard_v1", product_name="Voice minutes", spec=spec) == "price_new"
    client.v1.prices.create.assert_called_once_with({
        "currency": "usd", "lookup_key": "mp_minutes_standard_v1", "product_data": {"name": "Voice minutes"},
        "recurring": {"interval": "month", "usage_type": "metered", "meter": "mtr_1"},
        "billing_scheme": "tiered", "tiers_mode": "graduated",
        "tiers": [{"up_to": 10000, "unit_amount_decimal": "12"}, {"up_to": "inf", "unit_amount_decimal": "9"}]})
    client.v1.billing.meters.create.assert_not_called()


def test_ensure_price_reuses_the_lookup_key(client, gw):
    client.v1.prices.list.return_value = {"data": [{"id": "price_old"}]}
    spec = {"type": "licensed", "unit_amount": 50000, "interval": "month"}
    assert gw.ensure_price(lookup_key="mp_platform_fee_v1", product_name="Platform fee", spec=spec) == "price_old"
    client.v1.prices.create.assert_not_called()


def test_ensure_price_uses_the_given_product(client, gw):
    client.v1.prices.list.return_value = {"data": []}
    client.v1.prices.create.return_value = {"id": "price_fee"}
    spec = {"type": "licensed", "unit_amount": 1000, "interval": "month", "product": "mp_acme_growth"}
    assert gw.ensure_price(lookup_key="mp_acme_growth_fee_v1", product_name="Growth", spec=spec) == "price_fee"
    client.v1.prices.create.assert_called_once_with({
        "currency": "usd", "lookup_key": "mp_acme_growth_fee_v1", "product": "mp_acme_growth",
        "recurring": {"interval": "month"}, "unit_amount": 1000})


FP_SPEC = {"type": "licensed", "unit_amount": 2000, "interval": "month", "product": "mp_acme_growth",
           "fingerprint": "0123456789abcdef"}


def test_ensure_price_reuses_a_price_with_the_same_fingerprint(client, gw):
    client.v1.prices.list.return_value = {"data": [{"id": "price_same", "metadata": {"mp_fingerprint": "0123456789abcdef"}}]}
    assert gw.ensure_price(lookup_key="mp_acme_growth_fee_v1", product_name="Growth", spec=FP_SPEC) == "price_same"
    client.v1.prices.create.assert_not_called()
    client.v1.prices.update.assert_not_called()


def test_ensure_price_replaces_a_stale_price_and_transfers_the_lookup_key(client, gw):
    client.v1.prices.list.return_value = {"data": [{"id": "price_stale", "metadata": {"mp_fingerprint": "ffffffffffffffff"}}]}
    client.v1.prices.create.return_value = {"id": "price_new"}
    assert gw.ensure_price(lookup_key="mp_acme_growth_fee_v1", product_name="Growth", spec=FP_SPEC) == "price_new"
    client.v1.prices.create.assert_called_once_with({
        "currency": "usd", "lookup_key": "mp_acme_growth_fee_v1", "product": "mp_acme_growth",
        "recurring": {"interval": "month"}, "unit_amount": 2000,
        "metadata": {"mp_fingerprint": "0123456789abcdef"}, "transfer_lookup_key": True})
    client.v1.prices.update.assert_called_once_with("price_stale", {"active": False})  # an uncommitted version's price


def test_ensure_price_treats_a_price_without_fingerprint_as_stale(client, gw):
    client.v1.prices.list.return_value = {"data": [{"id": "price_legacy", "metadata": {}}]}
    client.v1.prices.create.return_value = {"id": "price_new"}
    assert gw.ensure_price(lookup_key="mp_acme_growth_fee_v1", product_name="Growth", spec=FP_SPEC) == "price_new"
    assert client.v1.prices.create.call_args.args[0]["transfer_lookup_key"] is True


def test_ensure_price_fingerprints_a_new_price(client, gw):
    client.v1.prices.list.return_value = {"data": []}
    client.v1.prices.create.return_value = {"id": "price_new"}
    gw.ensure_price(lookup_key="mp_acme_growth_fee_v1", product_name="Growth", spec=FP_SPEC)
    params = client.v1.prices.create.call_args.args[0]
    # Ruling S-6: always take the lookup key over; an archived holder is invisible to the active-only list.
    assert params["metadata"] == {"mp_fingerprint": "0123456789abcdef"} and params["transfer_lookup_key"] is True
    assert "fingerprint" not in params
    client.v1.prices.update.assert_not_called()


def test_ensure_price_takes_the_lookup_key_from_an_archived_holder(client, gw):
    # A price archived in the dashboard (or left by a DB reset on the same account) still holds the lookup key; it is
    # not in the active list, so only transfer_lookup_key lets the new price be created.
    def create(params):
        if not params.get("transfer_lookup_key"):
            raise stripe.InvalidRequestError("A price (`price_archived`) already uses that lookup key.", "lookup_key")
        return {"id": "price_new"}

    client.v1.prices.list.return_value = {"data": []}
    client.v1.prices.create.side_effect = create
    assert gw.ensure_price(lookup_key="mp_acme_growth_fee_v1", product_name="Growth", spec=FP_SPEC) == "price_new"
    client.v1.prices.update.assert_not_called()  # nothing to archive: the holder already is


def test_ensure_price_without_fingerprint_never_transfers_the_lookup_key(client, gw):
    client.v1.prices.list.return_value = {"data": []}
    client.v1.prices.create.return_value = {"id": "price_fee"}
    spec = {"type": "licensed", "unit_amount": 50000, "interval": "month"}
    gw.ensure_price(lookup_key="mp_platform_fee_v1", product_name="Platform fee", spec=spec)
    assert "transfer_lookup_key" not in client.v1.prices.create.call_args.args[0]  # Aurva's bootstrap unchanged


def test_cancel_meter_event_maps_a_refused_cancel(client, gw):
    client.v1.billing.meter_event_adjustments.create.side_effect = stripe.InvalidRequestError(
        "Meter event adjustments can only be made within 24 hours", None)
    with pytest.raises(stripe_gateway.MeterEventNotCancellable):
        gw.cancel_meter_event(event_name="voice_minutes", identifier="mp-inject-1")


def test_ensure_price_tolerates_a_failed_stale_archive(client, gw):
    client.v1.prices.list.return_value = {"data": [{"id": "price_stale", "metadata": {"mp_fingerprint": "ffffffffffffffff"}}]}
    client.v1.prices.create.return_value = {"id": "price_new"}
    client.v1.prices.update.side_effect = stripe.APIConnectionError("network down")
    assert gw.ensure_price(lookup_key="mp_acme_growth_fee_v1", product_name="Growth", spec=FP_SPEC) == "price_new"


def test_ensure_product_creates_it_with_the_given_id_when_missing(client, gw):
    client.v1.products.retrieve.side_effect = stripe.InvalidRequestError(
        "No such product: 'mp_acme_growth'", "id", code="resource_missing", http_status=404)
    client.v1.products.create.return_value = {"id": "mp_acme_growth"}
    assert gw.ensure_product(product_id="mp_acme_growth", name="Growth") == "mp_acme_growth"
    client.v1.products.create.assert_called_once_with({"id": "mp_acme_growth", "name": "Growth"})


def test_ensure_product_reuses_an_existing_product(client, gw):
    client.v1.products.retrieve.return_value = {"id": "mp_acme_growth", "name": "Growth", "active": True}
    assert gw.ensure_product(product_id="mp_acme_growth", name="Growth") == "mp_acme_growth"
    client.v1.products.create.assert_not_called()
    client.v1.products.update.assert_not_called()


def test_ensure_product_renames_and_reactivates(client, gw):
    client.v1.products.retrieve.return_value = {"id": "mp_acme_growth", "name": "Growth", "active": False}
    assert gw.ensure_product(product_id="mp_acme_growth", name="Growth Plus") == "mp_acme_growth"
    client.v1.products.update.assert_called_once_with("mp_acme_growth", {"name": "Growth Plus", "active": True})


def test_ensure_product_propagates_other_errors(client, gw):
    client.v1.products.retrieve.side_effect = stripe.InvalidRequestError("bad", "id", code="parameter_invalid")
    with pytest.raises(stripe.InvalidRequestError):
        gw.ensure_product(product_id="mp_acme_growth", name="Growth")
    client.v1.products.create.assert_not_called()


def test_archive_price_deactivates_it(client, gw):
    gw.archive_price("price_old")
    client.v1.prices.update.assert_called_once_with("price_old", {"active": False})


def test_schedule_plan_change_keeps_the_current_phase_until_effective_at(client, gw):
    client.v1.subscriptions.retrieve.return_value = {
        "id": "sub_1", "schedule": None,
        "items": {"data": [
            {"price": {"id": "price_platform", "recurring": {"usage_type": "licensed"}}, "quantity": 1},
            {"price": {"id": "price_std", "recurring": {"usage_type": "metered"}}}]}}
    client.v1.subscription_schedules.create.return_value = {
        "id": "sub_sched_1", "current_phase": {"start_date": 100, "end_date": 200},
        "phases": [{"start_date": 100, "end_date": 200, "discounts": [{"coupon": "co_1", "discount": None}]}]}
    client.v1.prices.retrieve.side_effect = lambda p: {"id": p, "recurring": {
        "usage_type": "metered" if p == "price_prem" else "licensed"}}
    sid = gw.schedule_plan_change(subscription_id="sub_1", new_price_ids=["price_platform", "price_prem"],
                                  effective_at=200, idempotency_key="deal_1")
    assert sid == "sub_sched_1"
    client.v1.subscription_schedules.create.assert_called_once_with(
        {"from_subscription": "sub_1"}, {"idempotency_key": "mp-schedule-deal_1"})
    client.v1.subscription_schedules.update.assert_called_once_with("sub_sched_1", {
        "end_behavior": "release", "proration_behavior": "none",
        "phases": [
            {"items": [{"price": "price_platform", "quantity": 1}, {"price": "price_std"}],
             "start_date": 100, "end_date": 200, "discounts": [{"coupon": "co_1"}]},
            {"items": [{"price": "price_platform", "quantity": 1}, {"price": "price_prem"}],
             "duration": {"interval": "month", "interval_count": 1}},
        ]})


def test_checkout_session_collects_address_and_omits_metered_quantity(client, gw):
    client.v1.checkout.sessions.create.return_value = {"url": "https://checkout.stripe.com/c/pay/cs_1"}
    url = gw.create_checkout_session(price_ids=["price_platform", "price_std"], metered_price_ids=["price_std"],
                                     success_url="https://app/ok", cancel_url="https://app/no", metadata={"a": "b"})
    assert url == "https://checkout.stripe.com/c/pay/cs_1"
    params = client.v1.checkout.sessions.create.call_args.args[0]
    assert params["mode"] == "subscription" and params["billing_address_collection"] == "required"
    assert params["line_items"] == [{"price": "price_platform", "quantity": 1}, {"price": "price_std"}]
    assert params["metadata"] == {"a": "b"}


# --- event pull (spike T0 Q6) ---------------------------------------------------------------------------------

def test_list_events_since_collects_pages_then_reverses(client, gw):
    e5, e4, e3 = ({"id": f"e{n}", "type": "invoice.created", "created": 100 + n} for n in (5, 4, 3))
    client.v1.events.list.side_effect = [{"data": [e5, e4], "has_more": True},
                                         {"data": [e3], "has_more": False}]
    assert gw.list_events_since(created_gte=100, types=stripe_gateway.PULLED_EVENT_TYPES) == [e3, e4, e5]
    first, second = (c.args[0] for c in client.v1.events.list.call_args_list)
    assert first == {"created": {"gte": 100}, "types": list(stripe_gateway.PULLED_EVENT_TYPES), "limit": 100}
    assert "starting_after" not in first
    assert second == {**first, "starting_after": "e4"}


def test_list_events_since_stops_on_an_empty_page(client, gw):
    client.v1.events.list.side_effect = [{"data": [], "has_more": True}]
    assert gw.list_events_since(created_gte=1, types=["invoice.created"]) == []
    assert client.v1.events.list.call_count == 1


def test_pulled_event_types_fit_stripe_limit():
    assert len(stripe_gateway.PULLED_EVENT_TYPES) <= 20
    assert len(set(stripe_gateway.PULLED_EVENT_TYPES)) == len(stripe_gateway.PULLED_EVENT_TYPES)
    assert {"invoice.created", "checkout.session.completed", "customer.subscription.updated",
            "billing.alert.triggered"} <= set(stripe_gateway.PULLED_EVENT_TYPES)


def test_is_transient_stripe_error():
    for exc in (stripe.APIConnectionError("down"), stripe.RateLimitError("slow down"), stripe.APIError("500")):
        assert stripe_gateway.is_transient_stripe_error(exc), type(exc).__name__
    for exc in (stripe.InvalidRequestError("No such invoice", "id", code="resource_missing"),
                stripe.AuthenticationError("bad key"), stripe.PermissionError("restricted"),
                RuntimeError("boom"), KeyError("in_1")):
        assert not stripe_gateway.is_transient_stripe_error(exc), type(exc).__name__


# --- check_access (Task 4 follow-up) -------------------------------------------------------------------------

def test_check_access_is_one_cheap_meter_read(client, gw):
    client.v1.billing.meters.list.return_value = {"data": []}
    assert gw.check_access() is None
    client.v1.billing.meters.list.assert_called_once_with({"limit": 1})


def test_check_access_maps_a_rejected_key(client, gw):
    client.v1.billing.meters.list.side_effect = stripe.AuthenticationError(
        "Invalid API Key provided: sk_test_****1234")
    with pytest.raises(stripe_gateway.InvalidStripeKey) as err:
        gw.check_access()
    assert err.value.__cause__ is None and "sk_test" not in str(err.value)


def test_check_access_maps_a_key_without_permission(client, gw):
    client.v1.billing.meters.list.side_effect = stripe.PermissionError(
        "The provided key 'rk_test_****1234' does not have the required permissions for this endpoint")
    with pytest.raises(stripe_gateway.AccountUnavailable) as err:
        gw.check_access()
    assert err.value.__cause__ is None and "rk_test" not in str(err.value)


def test_is_key_rejected():
    assert stripe_gateway.is_key_rejected(stripe.AuthenticationError("x"))
    assert stripe_gateway.is_key_rejected(stripe.PermissionError("x"))
    assert stripe_gateway.is_key_rejected(stripe_gateway.InvalidStripeKey())
    assert not stripe_gateway.is_key_rejected(stripe.APIConnectionError("x"))
    assert not stripe_gateway.is_key_rejected(RuntimeError("x"))
