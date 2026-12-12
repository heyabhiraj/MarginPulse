from app.money import (Tier, apply_percent_off_cents, billable_minutes, graduated_charge_cents, graduated_lines_cents,
                       line_cents, margin_bps, min_price_micros, parse_usd_to_micros, stripe_unit_amount_decimal,
                       tiers_from_json, tiers_to_json)
import pytest

# Tier prices are integer micros per display unit (Aurva's 12/10/9 c/min = 120,000/100,000/90,000 micros/min).
STANDARD = (Tier(10_000, 120_000), Tier(50_000, 100_000), Tier(None, 90_000))
PREMIUM = (Tier(10_000, 180_000), Tier(50_000, 160_000), Tier(None, 140_000))
TOKENS = (Tier(1_000_000, 2_000), Tier(None, 1_500))     # $0.002 then $0.0015 per 1K tokens


@pytest.mark.parametrize("qty,cents", [(0, 0), (10_000, 120_000), (18_010, 200_100), (40_120, 421_200), (60_050, 610_450)])
def test_whole_cent_plans_byte_identical(qty, cents):
    assert graduated_charge_cents(qty, STANDARD) == cents
    assert graduated_charge_cents(40_120, PREMIUM) == 661_920


def _legacy_cents(qty, cent_tiers):
    """The pre-micros charge: whole cents per minute, tier by tier."""
    total, floor = 0, 0
    for up_to, cents in cent_tiers:
        units = max(0, min(qty, up_to if up_to is not None else qty) - floor)
        total += units * cents
        if up_to is None or qty <= up_to:
            break
        floor = up_to
    return total


def test_whole_cent_plans_match_the_legacy_charge_for_every_seventh_quantity():
    std_cents = [(10_000, 12), (50_000, 10), (None, 9)]
    prem_cents = [(10_000, 18), (50_000, 16), (None, 14)]
    for qty in range(0, 200_001, 7):
        assert graduated_charge_cents(qty, STANDARD) == _legacy_cents(qty, std_cents), qty
        assert graduated_charge_cents(qty, PREMIUM) == _legacy_cents(qty, prem_cents), qty


@pytest.mark.parametrize("qty,cents", [(1_234_567, 235), (1_000_001, 200), (1_030_000, 205), (2_500, 1), (3_300, 1)])
def test_token_tiers_round_half_up_per_line(qty, cents):        # spike T0 Q1 table
    assert graduated_charge_cents(qty, TOKENS, per=1000) == cents


def test_graduated_lines_cents():
    assert graduated_lines_cents(1_000_001, TOKENS, per=1000) == [(1_000_000, 200), (1, 0)]
    assert graduated_lines_cents(1_234_567, TOKENS, per=1000) == [(1_000_000, 200), (234_567, 35)]
    assert graduated_lines_cents(1_000_000, TOKENS, per=1000) == [(1_000_000, 200)]   # an empty tier has no line
    assert graduated_lines_cents(0, TOKENS, per=1000) == []
    assert graduated_lines_cents(40_120, STANDARD) == [(10_000, 120_000), (30_120, 301_200)]


@pytest.mark.parametrize("units,micros,per,cents", [
    (234_567, 1_500, 1000, 35),   # 35.18505 -> 35
    (30_000, 1_500, 1000, 5),     # 4.5 -> 5 (half up, not banker's)
    (2_500, 2_000, 1000, 1),      # 0.5 -> 1
    (1, 1_500, 1000, 0),          # 0.00015 -> 0
    (1, 25_000, 1, 3),            # 2.5 -> 3 (banker's would give 2)
    (1, 15_000, 1, 2),            # 1.5 -> 2
    (30_120, 100_000, 1, 301_200),
    (0, 90_000, 1, 0),
])
def test_line_cents_rounds_half_up(units, micros, per, cents):
    assert line_cents(units, micros, per) == cents


def test_graduated_charge_keeps_todays_errors():
    with pytest.raises(ValueError):
        graduated_charge_cents(-1, STANDARD)
    with pytest.raises(ValueError):
        graduated_charge_cents(11, (Tier(10, 10_000),))
    with pytest.raises(ValueError):
        graduated_lines_cents(11, (Tier(10, 10_000),))
    with pytest.raises(ValueError):
        graduated_charge_cents(1, STANDARD, per=0)


@pytest.mark.parametrize("micros,per,text", [(2_000, 1000, "0.0002"), (1_500, 1000, "0.00015"), (120_000, 1, "12"), (125_000, 1, "12.5"), (1, 1000, "0.0000001")])
def test_stripe_unit_amount_decimal(micros, per, text):
    assert stripe_unit_amount_decimal(micros, per) == text


@pytest.mark.parametrize("micros,per,text", [(100_000, 1, "10"), (90_000, 1, "9"), (180_000, 1, "18"), (0, 1, "0"),
                                             (1, 1, "0.0001"), (2_000_000, 1000, "0.2")])
def test_stripe_unit_amount_decimal_has_no_exponent(micros, per, text):
    assert stripe_unit_amount_decimal(micros, per) == text


@pytest.mark.parametrize("micros,per", [(-1, 1), (1, 0), (1, 3)])   # 1/30,000 c has more than 12 decimals
def test_stripe_unit_amount_decimal_rejects(micros, per):
    with pytest.raises(ValueError):
        stripe_unit_amount_decimal(micros, per)


def test_tiers_roundtrip_json():
    data = [{"up_to": 10000, "unit_amount_micros": 120000}, {"up_to": None, "unit_amount_micros": 90000}]
    assert tiers_from_json(data) == (Tier(10000, 120000), Tier(None, 90000))
    assert tiers_to_json(tiers_from_json(data)) == data

@pytest.mark.parametrize("raw,micros", [("0.0690", 69_000), (0.5, 500_000), ("1", 1_000_000), (0, 0)])
def test_parse_usd(raw, micros):
    assert parse_usd_to_micros(raw) == micros

@pytest.mark.parametrize("raw", ["0.1234567", "-1", "NaN", "Infinity", "abc", "10000.000001", True, "1e999999999", "-1e999999999"])
def test_parse_usd_rejects(raw):
    with pytest.raises(ValueError):
        parse_usd_to_micros(raw)

def test_percent_off_floors_to_cent():
    assert apply_percent_off_cents(471_200, 10) == 424_080
    assert apply_percent_off_cents(660_450, 30) == 462_315

@pytest.mark.parametrize("seconds,minutes", [(0, 0), (9, 0), (10, 1), (60, 1), (61, 2), (412, 7)])
def test_billable_minutes(seconds, minutes):
    assert billable_minutes(seconds) == minutes

def test_margin_bps():
    assert margin_bps(471_200, 40_120 * 125_000) == -643
    assert margin_bps(660_450, 60_050 * 45_000) == 5908
    assert margin_bps(0, 10) is None


@pytest.mark.parametrize("cost,floor,expected", [(125_000, 2500, 166_667), (45_000, 2500, 60_000), (60_001, 2500, 80_002)])
def test_min_price_micros(cost, floor, expected):
    assert min_price_micros(cost, floor) == expected


def test_weighted_units_rounds_up_and_validates():
    from app.money import weighted_units
    assert weighted_units(31_200, 6000, 2000, per=1000) == 39_000
    assert weighted_units(1, 5000, 1_000_000) == 1
    assert weighted_units(0, 5000, 1_000_000) == 0
    for bad in [(10, 0, 5), (10, 10_000, 5), (10, 5000, 0), (-1, 5000, 5)]:
        with pytest.raises(ValueError):
            weighted_units(*bad)
