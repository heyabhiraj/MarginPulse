"""Throwaway Stripe SANDBOX spike T0 for the self-serve MVP (one function per question).

Run: set -a; . ./.env; set +a; .venv/bin/python backend/scripts/spike_selfserve.py
Key: SELF_SERVE_STRIPE_KEY else STRIPE_SECRET_KEY (test mode only; never printed).
Everything created is tagged metadata spike=selfserve-t0 and cleaned up at the end.
"""
from __future__ import annotations

import json
import os
import sys
import time

import stripe

TAG = {"spike": "selfserve-t0"}
T = int(time.time())
ADDR = {"line1": "510 Townsend St", "city": "San Francisco", "state": "CA",
        "postal_code": "94103", "country": "US"}
S: dict = {"clocks": [], "customers": [], "cleanup_errors": []}
v1 = None


def load_key() -> str:
    key = (os.environ.get("SELF_SERVE_STRIPE_KEY") or os.environ.get("STRIPE_SECRET_KEY") or "").strip()
    if not key.startswith(("sk_test_", "rk_test_")):
        sys.exit("Refusing to run: need a test-mode key in SELF_SERVE_STRIPE_KEY / STRIPE_SECRET_KEY")
    return key


def out(label, obj=None):
    if obj is not None:
        obj = obj.to_dict() if hasattr(obj, "to_dict") else obj
        print(f"[{label}] {json.dumps(obj, default=str)}", flush=True)
    else:
        print(f"[{label}]", flush=True)


def err(label, e):
    print(f"[{label}] ERROR {type(e).__name__}: {getattr(e, 'user_message', None) or e}", flush=True)


def poll(fn, ok, timeout, interval=3.0):
    t0 = time.time()
    while True:
        val = fn()
        if ok(val):
            return val, time.time() - t0
        if time.time() - t0 > timeout:
            return val, None
        time.sleep(interval)


def mk_customer(clock, name):
    kw = {"name": f"{name} {T}", "email": f"{name.lower()}-{T}@example.com", "address": ADDR,
          "metadata": TAG}
    if clock:
        kw["test_clock"] = clock
    c = v1.customers.create(kw)
    pm = v1.payment_methods.attach("pm_card_visa", {"customer": c.id})
    v1.customers.update(c.id, {"invoice_settings": {"default_payment_method": pm.id}})
    S["customers"].append(c.id)
    return c.id, pm.id


def mk_sub(cust, pm, items, **kw):
    return v1.subscriptions.create({"customer": cust, "default_payment_method": pm, "off_session": True,
                                    "items": items, "metadata": TAG, **kw})


def send(cust, ident, value, ts):
    return v1.billing.meter_events.create({
        "event_name": S["event_name"], "identifier": ident, "timestamp": ts,
        "payload": {"stripe_customer_id": cust, "value": str(value)}})


def summary_total(cust, ts):
    start = (ts // 60) * 60 - 3600
    res = v1.billing.meters.event_summaries.list(S["meter"], {
        "customer": cust, "start_time": start, "end_time": start + 86400})
    return sum(float(s.aggregated_value) for s in res.data)


# ---------------------------------------------------------------- setup
def setup():
    S["event_name"] = f"spike_ss_t0_{T}"
    m = v1.billing.meters.create({"display_name": f"Spike selfserve t0 {T}", "event_name": S["event_name"],
                                  "default_aggregation": {"formula": "sum"},
                                  "customer_mapping": {"event_payload_key": "stripe_customer_id", "type": "by_id"},
                                  "value_settings": {"event_payload_key": "value"}})
    S["meter"] = m.id
    prod = v1.products.create({"name": f"Spike selfserve plan {T}", "metadata": TAG})
    S["product"] = prod.id
    fee = v1.prices.create({"currency": "usd", "unit_amount": 1000, "recurring": {"interval": "month"},
                            "product": prod.id, "metadata": TAG})
    met = v1.prices.create({"currency": "usd", "product": prod.id, "metadata": TAG,
                            "recurring": {"interval": "month", "usage_type": "metered", "meter": m.id},
                            "billing_scheme": "tiered", "tiers_mode": "graduated",
                            "tiers": [{"up_to": 1000000, "unit_amount_decimal": "0.0002"},
                                      {"up_to": "inf", "unit_amount_decimal": "0.00015"}]})
    S["fee"], S["met"] = fee.id, met.id
    out("setup", {"meter": m.id, "fee": fee.id, "metered": met.id,
                  "tiers": [{"up_to": t.up_to, "unit_amount_decimal": t.unit_amount_decimal}
                            for t in met.tiers] if met.get("tiers") else None})
    for n in (1, 2, 3):
        c = v1.test_helpers.test_clocks.create({"frozen_time": int(time.time()), "name": f"ss-t0-{T}-{n}"})
        S["clocks"].append(c.id)
        S[f"frozen{n}"] = c.frozen_time
    # clock1: A,B,F  clock2: G,H,C  clock3: D (send_invoice)
    S["cust"] = {}
    for nm, ck in (("A", 0), ("B", 0), ("F", 0), ("G", 1), ("H", 1), ("C", 1)):
        cid, pm = mk_customer(S["clocks"][ck], nm)
        S["cust"][nm] = cid
        S.setdefault("sub", {})[nm] = mk_sub(cid, pm, [{"price": fee.id}, {"price": met.id}]).id
    cid, pm = mk_customer(S["clocks"][2], "D")
    S["cust"]["D"] = cid
    S["pm_D"] = pm
    # E: no clock, for the billing alert
    cid, pm = mk_customer(None, "E")
    S["cust"]["E"] = cid
    S["sub"]["E"] = mk_sub(cid, pm, [{"price": fee.id}, {"price": met.id}]).id
    out("customers", S["cust"])


# ---------------------------------------------------------------- Q1 events + Q3 alert creation
def send_usage():
    q = {"A": 1234567, "B": 1000001, "F": 1030000, "G": 2500, "H": 3300}
    for nm, val in q.items():
        ts = S["frozen1"] if nm in "ABF" else S["frozen2"]
        send(S["cust"][nm], f"q1-{nm}-{T}", val, ts)
    # Q2 events on C (clock2)
    ts = S["frozen2"]
    for i, val in ((1, 100000), (2, 50000), (3, 7000)):
        send(S["cust"]["C"], f"c{i}-{T}", val, ts)
    S["c_sent_at"] = time.time()
    out("send_usage", q)


def q3_create_alert():
    cust = S["cust"]["E"]
    S["alert_t0"] = int(time.time()) - 5
    params = {"title": f"spike alert {T}", "alert_type": "usage_threshold",
              "usage_threshold": {"gte": 1000, "meter": S["meter"], "recurrence": "one_time",
                                  "filters": [{"customer": cust, "type": "customer"}]}}
    try:
        a = v1.billing.alerts.create(params)
        S["alert"] = a.id
        out("Q3.create_params_accepted", params)
        out("Q3.alert", {"id": a.id, "status": a.status, "alert_type": a.alert_type})
    except stripe.StripeError as e:
        err("Q3.create", e)
        return
    try:
        if a.status != "active":
            a = v1.billing.alerts.activate(a.id)
            out("Q3.activated", {"status": a.status})
    except stripe.StripeError as e:
        err("Q3.activate", e)
    now = int(time.time())
    for i, val in ((1, 800), (2, 1700)):
        send(cust, f"e{i}-{T}", val, now)
    out("Q3.sent_usage_total_2500_at", now)


def q3_poll():
    try:
        def f():
            return v1.events.list({"types": ["billing.alert.triggered"],
                                   "created": {"gte": S["alert_t0"]}, "limit": 10}).data
        evs, dt = poll(f, lambda l: len(l) > 0, max(5, 300 - (time.time() - S["alert_t0"])), 10)
        if evs:
            out("Q3.event_after_s", round(time.time() - S["alert_t0"], 1))
            for e in evs:
                out("Q3.event_payload", e)
        else:
            out("Q3.no_event_within_s", round(time.time() - S["alert_t0"], 1))
    except stripe.StripeError as e:
        err("Q3.poll", e)


# ---------------------------------------------------------------- Q2a pre-draft cancel
def q2_pre_cancel():
    cust = S["cust"]["C"]
    ts = S["frozen2"]
    before, dt = poll(lambda: summary_total(cust, ts), lambda t: t == 157000, 180)
    out("Q2.summary_before_cancel", {"total": before, "wait_s": dt})
    params = {"event_name": S["event_name"], "type": "cancel", "cancel": {"identifier": f"c3-{T}"}}
    t0 = time.time()
    try:
        adj = v1.billing.meter_event_adjustments.create(params)
        out("Q2.adjustment_params_ok", params)
        out("Q2.adjustment_obj", adj)
    except stripe.StripeError as e:
        err("Q2.adjust", e)
        return
    after, dt = poll(lambda: summary_total(cust, ts), lambda t: t == 150000, 300, 3)
    out("Q2.summary_after_cancel", {"total": after, "seconds_to_reflect": None if dt is None else round(dt, 1)})
    S["q2_cancel_t0"] = t0


# ---------------------------------------------------------------- advance
def advance():
    for n in (1, 2, 3):
        sub_ends = []
        ck = S["clocks"][n - 1]
        for cid in S["customers"]:
            pass
    # period end: read from sub A (clock1/2 same start); D sub created later in q7 → advance clock3 later
    sa = v1.subscriptions.retrieve(S["sub"]["A"])
    pe = max(i["current_period_end"] for i in sa["items"]["data"])
    S["period_end"] = pe
    for ck in S["clocks"][:2]:
        v1.test_helpers.test_clocks.advance(ck, {"frozen_time": pe + 600})
    for ck in S["clocks"][:2]:
        c, dt = poll(lambda: v1.test_helpers.test_clocks.retrieve(ck), lambda c: c.status == "ready", 300)
        out("advance", {"clock": ck, "status": c.status, "wait_s": dt})


def renewal(cust):
    def f():
        return [i for i in v1.invoices.list({"customer": cust, "limit": 10}).data
                if i.billing_reason == "subscription_cycle"]
    l, _ = poll(f, lambda l: len(l) > 0, 180)
    return l[0] if l else None


def lines_of(inv_id):
    inv = v1.invoices.retrieve(inv_id)
    ls = [{"desc": l.description, "qty": l.quantity, "amount": l.amount,
           "ua_dec": (l.get("pricing") or {}).get("unit_amount_decimal"),
           "period": [l.period.start, l.period.end]} for l in inv.lines.data]
    return inv, ls


def q1():
    S["draft"] = {}
    for nm in ("A", "B", "F", "G", "H", "C"):
        inv = renewal(S["cust"][nm])
        if not inv:
            out(f"Q1.{nm}", "no renewal invoice"); continue
        try:
            v1.invoices.update(inv.id, {"auto_advance": False})
        except stripe.StripeError as e:
            err("Q1.hold", e)
        inv, ls = lines_of(inv.id)
        S["draft"][nm] = inv.id
        out(f"Q1.{nm}", {"invoice": inv.id, "status": inv.status, "total": inv.total,
                          "subtotal": inv.subtotal, "n_lines": len(ls), "lines": ls})


def q2_post_draft():
    cust, inv_id = S["cust"]["C"], S["draft"].get("C")
    if not inv_id:
        out("Q2.post_draft", "no draft"); return
    _, before = lines_of(inv_id)
    out("Q2.draft_before_cancel_c2", before)
    params = {"event_name": S["event_name"], "type": "cancel", "cancel": {"identifier": f"c2-{T}"}}
    try:
        adj = v1.billing.meter_event_adjustments.create(params)
        out("Q2.post_draft_adjustment_ok", {"params": params, "status": adj.status})
    except stripe.StripeError as e:
        err("Q2.post_draft_adjust", e)
    summ, dt = poll(lambda: summary_total(cust, S["frozen2"]), lambda t: t == 100000, 180, 3)
    out("Q2.summary_after_c2_cancel", {"total": summ, "wait_s": dt})
    time.sleep(30)
    inv, after = lines_of(inv_id)
    out("Q2.draft_after_cancel_c2_30s", after)
    # does finalization pick up the cancellation?
    try:
        fin = v1.invoices.finalize_invoice(inv_id, {"auto_advance": False})
        _, fl = lines_of(inv_id)
        out("Q2.finalized_lines", {"status": fin.status, "total": fin.total, "lines": fl})
    except stripe.StripeError as e:
        err("Q2.finalize", e)


# ---------------------------------------------------------------- Q7
def q7():
    inv_id = S["draft"].get("A")
    if inv_id:
        try:
            inv = v1.invoices.update(inv_id, {"footer": "Verified against the usage ledger by MarginPulse · ledger #abcd1234 · 3 events",
                                              "custom_fields": [{"name": "Usage verified", "value": "MarginPulse"}]})
            out("Q7.draft_update_ok", {"id": inv.id, "status": inv.status, "footer": inv.footer,
                                       "custom_fields": inv.custom_fields})
            fin = v1.invoices.finalize_invoice(inv_id, {"auto_advance": False})
            out("Q7.finalized_keeps_fields", {"status": fin.status, "footer": fin.footer,
                                              "custom_fields": fin.custom_fields,
                                              "hosted_invoice_url": bool(fin.hosted_invoice_url)})
        except stripe.StripeError as e:
            err("Q7.footer", e)
    try:
        sub = v1.subscriptions.create({
            "customer": S["cust"]["D"], "collection_method": "send_invoice", "days_until_due": 30,
            "items": [{"price": S["fee"]}, {"price": S["met"]}], "metadata": TAG})
        li = v1.invoices.retrieve(sub.latest_invoice)
        out("Q7.send_invoice_first_invoice", {"id": li.id, "status": li.status,
                                              "collection_method": li.collection_method,
                                              "auto_advance": li.auto_advance, "due_date": li.due_date,
                                              "hosted_invoice_url": li.hosted_invoice_url})
        if li.status == "draft":
            v1.invoices.update(li.id, {"auto_advance": False, "footer": "Verified by MarginPulse"})
            fin = v1.invoices.finalize_invoice(li.id, {"auto_advance": False})
            out("Q7.finalized", {"status": fin.status, "due_date": fin.due_date,
                                 "hosted_invoice_url_set": bool(fin.hosted_invoice_url),
                                 "hosted_url_prefix": (fin.hosted_invoice_url or "")[:40]})
            sent = v1.invoices.send_invoice(li.id)
            out("Q7.sent", {"status": sent.status, "hosted_invoice_url_set": bool(sent.hosted_invoice_url),
                            "footer": sent.footer})
        else:
            out("Q7.note", "first invoice not draft; cannot run draft path")
    except stripe.StripeError as e:
        err("Q7.send_invoice", e)


# ---------------------------------------------------------------- Q4
def q4():
    try:
        cp = v1.coupons.create({"percent_off": 10, "duration": "once", "name": "spike", "metadata": TAG})
        S["coupon"] = cp.id
        q = v1.quotes.create({"customer": S["cust"]["A"], "metadata": TAG,
                              "line_items": [{"price": S["fee"], "quantity": 1}, {"price": S["met"]}],
                              "discounts": [{"coupon": cp.id}]})
        out("Q4.created", {"id": q.id, "status": q.status, "amount_total": q.amount_total})
        S["quote"] = q.id
    except stripe.StripeError as e:
        err("Q4.create", e)
        # fallback to see whether the fee price alone works
        try:
            q = v1.quotes.create({"customer": S["cust"]["A"], "metadata": TAG,
                                  "line_items": [{"price": S["fee"], "quantity": 1}]})
            S["quote"] = q.id
            out("Q4.fee_only_created", q.id)
        except stripe.StripeError as e2:
            err("Q4.fee_only", e2); return
    try:
        fq = v1.quotes.finalize_quote(S["quote"])
        out("Q4.finalized", {"status": fq.status, "amount_total": fq.amount_total})
    except stripe.StripeError as e:
        err("Q4.finalize", e); return
    try:
        pdf = v1.quotes.pdf(S["quote"])
        data = b"".join(pdf.stream()) if hasattr(pdf, "stream") else bytes(pdf)
        out("Q4.pdf", {"call": "client.v1.quotes.pdf(id)", "type": type(pdf).__name__,
                       "bytes": len(data), "magic": data[:5].decode("latin1")})
    except Exception as e:
        err("Q4.pdf", e)


# ---------------------------------------------------------------- Q5
def q5():
    try:
        cfgs = v1.billing_portal.configurations.list({"limit": 10})
        out("Q5.existing_configs", [{"id": c.id, "active": c.active, "is_default": c.is_default} for c in cfgs.data])
        if not cfgs.data:
            c = v1.billing_portal.configurations.create({
                "business_profile": {"headline": "MarginPulse spike"},
                "features": {"invoice_history": {"enabled": True},
                             "payment_method_update": {"enabled": True}},
                "metadata": TAG})
            S["portal_cfg"] = c.id
            out("Q5.created_config", {"id": c.id, "is_default": c.is_default})
        s = v1.billing_portal.sessions.create({"customer": S["cust"]["A"],
                                               "return_url": "http://localhost:3000/dashboard"})
        out("Q5.session", {"id": s.id, "url_shape": (s.url or "").split("?")[0][:60] + "...",
                           "url_has_session_path": "/session/" in (s.url or ""), "return_url": s.return_url})
    except stripe.StripeError as e:
        err("Q5", e)


# ---------------------------------------------------------------- Q6
TYPES = ["invoice.created", "invoice.paid", "invoice.payment_succeeded", "invoice.payment_failed",
         "invoice.finalized", "checkout.session.completed", "customer.subscription.created",
         "customer.subscription.updated", "customer.subscription.deleted", "billing.alert.triggered"]
MORE = ["customer.created", "customer.updated", "customer.deleted", "invoice.updated", "invoice.sent",
        "invoice.voided", "invoice.finalization_failed", "invoiceitem.created", "quote.created",
        "quote.finalized", "coupon.created", "price.created", "product.created"]


def q6():
    t = S["alert_t0"] - 600
    try:
        r = v1.events.list({"created": {"gt": t}, "types": TYPES, "limit": 100})
        cr = [e.created for e in r.data]
        out("Q6.page1", {"n": len(r.data), "has_more": r.has_more,
                         "newest_first": cr == sorted(cr, reverse=True), "first_last": [cr[0], cr[-1]] if cr else None})
        # paging with small limit
        p1 = v1.events.list({"created": {"gt": t}, "types": TYPES, "limit": 3})
        if p1.data:
            p2 = v1.events.list({"created": {"gt": t}, "types": TYPES, "limit": 3, "starting_after": p1.data[-1].id})
            out("Q6.paging", {"p1": [e.id for e in p1.data], "p1_has_more": p1.has_more,
                              "p2": [e.id for e in p2.data],
                              "p2_older_than_p1": all(a.created <= p1.data[-1].created for a in p2.data)})
        # oldest-first by ending_before walk
        out("Q6.types_ok_10", True)
    except stripe.StripeError as e:
        err("Q6", e); return
    allt = TYPES + MORE
    for n in (20, 21, len(allt)):
        try:
            v1.events.list({"types": allt[:n], "limit": 1})
            out(f"Q6.types_{n}", "accepted")
        except stripe.StripeError as e:
            err(f"Q6.types_{n}", e)


# ---------------------------------------------------------------- cleanup
def cleanup():
    def t(label, fn):
        try:
            fn()
        except Exception as e:
            S["cleanup_errors"].append(f"{label}: {type(e).__name__}: {e}")
    if S.get("alert"):
        t("alert", lambda: v1.billing.alerts.deactivate(S["alert"]))
        t("alert-archive", lambda: v1.billing.alerts.archive(S["alert"]))
    if S.get("sub", {}).get("E"):
        t("subE", lambda: v1.subscriptions.cancel(S["sub"]["E"]))
    if S.get("cust", {}).get("E"):
        t("custE", lambda: v1.customers.delete(S["cust"]["E"]))
    for ck in S["clocks"]:
        t(f"clock {ck}", lambda ck=ck: v1.test_helpers.test_clocks.delete(ck))
    for p in (S.get("fee"), S.get("met")):
        if p:
            t(f"price {p}", lambda p=p: v1.prices.update(p, {"active": False}))
    if S.get("product"):
        t("product", lambda: v1.products.update(S["product"], {"active": False}))
    if S.get("coupon"):
        t("coupon", lambda: v1.coupons.delete(S["coupon"]))
    if S.get("portal_cfg"):
        t("portal", lambda: v1.billing_portal.configurations.update(S["portal_cfg"], {"active": False}))
    if S.get("meter"):
        t("meter", lambda: v1.billing.meters.deactivate(S["meter"]))
    out("cleanup_errors", S["cleanup_errors"])


def main():
    global v1
    client = stripe.StripeClient(load_key(), stripe_version="2025-11-17.clover")
    v1 = client.v1
    try:
        setup()
        send_usage()
        q3_create_alert()
        q2_pre_cancel()
        advance()
        q1()
        q2_post_draft()
        q7()
        q4()
        q5()
        q6()
        q3_poll()
    except Exception as e:
        err("FATAL", e)
        import traceback; traceback.print_exc()
    finally:
        cleanup()


if __name__ == "__main__":
    main()
