from app.margin import CostBasis
from app.money import Tier
from app.policy import PlanTerms, add_months, evaluate, next_effective_period_start, notice_due
from tests.factories import ts

STD = PlanTerms("standard", 50_000, (Tier(10_000, 120_000), Tier(50_000, 100_000), Tier(None, 90_000)))
PREM = PlanTerms("premium", 50_000, (Tier(10_000, 180_000), Tier(50_000, 160_000), Tier(None, 140_000)))

def test_lantern_30_percent_allowed():
    d = evaluate(customer_name="Lantern Retail", basis=CostBasis(45_000, 60_050, "trailing_30d"), plan=STD, percent_off=30, floor_bps=2500, change="discount")
    assert d.allowed and d.price_micros_per_min == 76_988 and d.min_price_micros_per_min == 60_000

def test_bluefin_10_percent_blocked_with_exact_copy():
    d = evaluate(customer_name="Bluefin Health", basis=CostBasis(125_000, 40_120, "trailing_30d"), plan=STD, percent_off=10, floor_bps=2500, change="discount")
    assert not d.allowed and d.price_micros_per_min == 105_702 and d.min_price_micros_per_min == 166_667
    assert d.explanation == ("Bluefin Health's calls cost $0.125/min over the last 30 days. At your 25% floor the lowest price "
                             "you can charge is $0.167/min. This discount would charge $0.106/min.")

def test_bluefin_premium_allowed():
    d = evaluate(customer_name="Bluefin Health", basis=CostBasis(125_000, 40_120, "trailing_30d"), plan=PREM, percent_off=0, floor_bps=2500, change="plan")
    assert d.allowed and d.price_micros_per_min == 177_447 and d.margin_bps_after == 2956

def test_boundary_equal_is_allowed_one_below_is_blocked():
    plan = PlanTerms("flat", 0, (Tier(None, 80_000),))                 # 80,000 micros/min
    assert evaluate(customer_name="X", basis=CostBasis(60_000, 1000, "trailing_30d"), plan=plan, percent_off=0, floor_bps=2500, change="plan").allowed
    assert not evaluate(customer_name="X", basis=CostBasis(60_001, 1000, "trailing_30d"), plan=plan, percent_off=0, floor_bps=2500, change="plan").allowed

def test_full_discount_is_blocked_and_default_note_added():
    d = evaluate(customer_name="Harbor Telecare", basis=CostBasis(60_000, 120, "default"), plan=STD, percent_off=100, floor_bps=2500, change="discount")
    assert not d.allowed and d.explanation.endswith("Not enough call history for Harbor Telecare (120 min). Using your default cost of $0.060/min.")

def test_r2_dates():
    assert next_effective_period_start(period_end=ts("2027-01-10"), now=ts("2026-12-10"), notice_days=14) == ts("2027-01-10")
    assert notice_due(ts("2027-01-10"), 14) == ts("2026-12-27")
    assert next_effective_period_start(period_end=ts("2027-01-10"), now=ts("2026-12-30"), notice_days=14) == ts("2027-02-10")
    assert add_months(ts("2027-01-31"), 1) == ts("2027-02-28")


def test_policy_text_tokens():
    from app.units import unit_spec
    d = evaluate(customer_name="Acme Client One", basis=CostBasis(1500, 1_000_000, "trailing_30d"),
                 plan=PlanTerms("growth", 0, (Tier(None, 2_000),), per=1000), percent_off=40, floor_bps=2500,
                 change="discount", unit=unit_spec("tokens"))
    assert not d.allowed and d.explanation == (
        "Acme Client One's usage costs $0.0015/1K tokens over the last 30 days. "
        "At your 25% floor the lowest price you can charge is $0.002/1K tokens. "
        "This discount would charge $0.0012/1K tokens.")


def test_policy_text_tokens_default_note_and_allowed():
    from app.units import unit_spec
    u = unit_spec("tokens")
    plan = PlanTerms("growth", 0, (Tier(None, 2_000),), per=1000)
    d = evaluate(customer_name="Acme", basis=CostBasis(1500, 500_000, "default"), plan=plan, percent_off=0,
                 floor_bps=2500, change="plan", unit=u)
    assert d.allowed and d.explanation == ("Allowed. Acme would pay $0.002/1K tokens, above your minimum of "
                                           "$0.002/1K tokens. Not enough usage history for Acme (500000 tokens). "
                                           "Using your default cost of $0.0015/1K tokens.")


def test_format_usd_per_unit():
    from app.policy import format_usd_per_unit
    from app.units import unit_spec
    t = unit_spec("tokens")
    assert [format_usd_per_unit(m, t) for m in (1500, 2000, 12000, 1_000_000, 1)] == [
        "$0.0015", "$0.002", "$0.012", "$1.000", "$0.000001"]
    assert format_usd_per_unit(125_000, unit_spec("minutes")) == "$0.125"
    assert format_usd_per_unit(125_000, None) == "$0.125"
