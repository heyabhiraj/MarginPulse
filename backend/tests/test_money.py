from app.money import (Tier, apply_percent_off_cents, billable_minutes, graduated_charge_cents,
                       margin_bps, min_price_micros, parse_usd_to_micros, tiers_from_json)
import pytest

STANDARD = (Tier(10_000, 12), Tier(50_000, 10), Tier(None, 9))
PREMIUM = (Tier(10_000, 18), Tier(50_000, 16), Tier(None, 14))

@pytest.mark.parametrize("qty,expected", [(0, 0), (10_000, 120_000), (18_010, 200_100), (40_120, 421_200), (60_050, 610_450)])
def test_graduated_standard(qty, expected):
    assert graduated_charge_cents(qty, STANDARD) == expected

def test_graduated_premium():
    assert graduated_charge_cents(40_120, PREMIUM) == 661_920

def test_tiers_roundtrip_json():
    assert tiers_from_json([{"up_to": 10000, "unit_amount_cents": 12}, {"up_to": None, "unit_amount_cents": 9}]) == (Tier(10000, 12), Tier(None, 9))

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
