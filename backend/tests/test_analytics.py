import pytest
from pydantic import ValidationError

from app.analytics import analyze_customers, detect_margin_leakage, parse_customer_csv, simulate_pricing
from app.config import Settings


def test_csv_deduplicates_rows_and_reports_invalid_values():
    csv_content = b"""customer_id,customer_name,revenue,infrastructure_cost,ai_api_cost,storage_cost,processing_cost,usage_units
c1,Acme,100,10,20,5,5,10
c1,Acme,100,10,20,5,5,10
c2,Bad,-1,1,1,1,1,2
"""
    rows, issues = parse_customer_csv(csv_content)
    assert len(rows) == 1
    assert len(issues) == 2
    result = analyze_customers(rows)
    assert result["summary"]["contribution_margin"] == 60
    assert result["customers"][0]["contribution_margin_pct"] == 60


def test_zero_revenue_has_no_percentage_and_zero_usage_has_no_unit_cost():
    rows = [{
        "customer_id": "zero", "customer_name": "Zero", "revenue": 0,
        "infrastructure_cost": 2, "ai_api_cost": 0, "storage_cost": 0,
        "processing_cost": 0, "usage_units": 0,
    }]
    customer = analyze_customers(rows)["customers"][0]
    assert customer["contribution_margin"] == -2
    assert customer["contribution_margin_pct"] is None
    assert customer["cost_per_usage_unit"] is None
    assert customer["classification"] == "loss-making"


def test_leakage_and_pricing_simulation_are_deterministic():
    customers = analyze_customers([{
        "customer_id": "c1", "customer_name": "Acme", "revenue": 100,
        "infrastructure_cost": 30, "ai_api_cost": 60, "storage_cost": 0,
        "processing_cost": 0, "usage_units": 100,
    }])["customers"]
    assert any(item["type"] == "high_cost_ratio" for item in detect_margin_leakage(customers))
    categories = [item["message"] for item in detect_margin_leakage(customers) if item["type"] == "cost_category"]
    assert "Ai Api Cost is the largest cost category" in categories[0]
    assert all("largest cost category" not in message for message in categories[1:])
    result = simulate_pricing(customers, 10)
    assert result["projected_revenue"] == 110
    assert result["projected_contribution_margin"] == 20
    with pytest.raises(ValueError):
        simulate_pricing(customers, 501)


def test_csv_requires_expected_headers():
    with pytest.raises(ValueError, match="missing required columns"):
        parse_customer_csv(b"customer_id,revenue\nc1,100\n")


def test_finite_values_that_overflow_an_aggregate_are_rejected():
    rows = [
        {"customer_id": "large", "revenue": 1e308},
        {"customer_id": "large", "revenue": 1e308},
    ]
    with pytest.raises(ValueError, match="supported numeric range"):
        analyze_customers(rows)


def test_unit_rates_that_overflow_are_rejected():
    rows = [{
        "customer_id": "tiny-usage", "revenue": 1e308, "infrastructure_cost": 0,
        "ai_api_cost": 0, "storage_cost": 0, "processing_cost": 0, "usage_units": 1e-308,
    }]
    with pytest.raises(ValueError, match="supported numeric range"):
        analyze_customers(rows)


def test_non_finite_configured_prices_are_rejected():
    with pytest.raises(ValidationError):
        Settings(pricing_simulation_price=float("inf"))
    with pytest.raises(ValidationError, match="whole cents"):
        Settings(pricing_simulation_price=0.001)
