import csv
import io
import math
import re
from collections import defaultdict
from typing import Any

from app.config import settings


NUMERIC_FIELDS = (
    "revenue",
    "infrastructure_cost",
    "ai_api_cost",
    "storage_cost",
    "processing_cost",
    "usage_units",
)
COST_FIELDS = NUMERIC_FIELDS[1:5]
REQUIRED_FIELDS = ("customer_id", "customer_name", *NUMERIC_FIELDS)
CURRENCY_FIELD = "currency"
SUPPORTED_CURRENCIES = frozenset("""
    AED ARS AUD BDT BGN BHD BRL CAD CHF CLP CNY COP CZK DKK EGP EUR GBP HKD HUF IDR
    ILS INR ISK JOD JPY KES KRW KWD LKR MAD MXN MYR NGN NOK NPR NZD OMR PEN PHP PKR
    PLN QAR RON SAR SEK SGD THB TRY TWD TZS UAH UGX USD VND ZAR
""".split())


def _number(value: Any) -> float:
    try:
        result = float(value)
    except OverflowError as exc:
        raise ValueError("number exceeds the supported numeric range") from exc
    if not math.isfinite(result):
        raise ValueError("non-finite number")
    return result


def _finite(value: float) -> float:
    if not math.isfinite(value):
        raise ValueError("calculation exceeds the supported numeric range")
    return value


def _safe_sum(values) -> float:
    try:
        return _finite(math.fsum(values))
    except OverflowError as exc:
        raise ValueError("calculation exceeds the supported numeric range") from exc


def _safe_ratio(numerator: float, denominator: float) -> float:
    return _finite(numerator / denominator)


def _rounded(value: float, digits: int) -> float:
    return round(_finite(value), digits)


def parse_customer_csv(content: bytes, max_rows: int = 10_000) -> tuple[list[dict[str, Any]], list[str]]:
    try:
        text = content.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text))
    except (UnicodeDecodeError, csv.Error) as exc:
        raise ValueError("CSV must be valid UTF-8 text") from exc
    fields = {str(field).strip() for field in (reader.fieldnames or [])}
    missing = set(REQUIRED_FIELDS) - fields
    if missing:
        raise ValueError(f"CSV is missing required columns: {', '.join(sorted(missing))}")

    rows: list[dict[str, Any]] = []
    issues: list[str] = []
    seen: set[tuple[Any, ...]] = set()
    for row_number, raw in enumerate(reader, start=2):
        if row_number > max_rows + 1:
            raise ValueError(f"CSV exceeds the {max_rows:,}-row limit")
        raw = {str(key).strip(): value for key, value in raw.items() if key is not None}
        try:
            customer_id = str(raw.get("customer_id", "")).strip()
            customer_name = str(raw.get("customer_name", "")).strip()
            if not customer_id:
                raise ValueError("customer_id is required")
            values = {key: _number(raw.get(key, "")) for key in NUMERIC_FIELDS}
            if any(values[key] < 0 for key in NUMERIC_FIELDS):
                raise ValueError("negative financial and usage values are not accepted")
            currency = str(raw.get(CURRENCY_FIELD, "USD") or "USD").strip().upper()
            if not re.fullmatch(r"[A-Z]{3}", currency) or currency not in SUPPORTED_CURRENCIES:
                raise ValueError("invalid ISO currency code")
            normalized = {"customer_id": customer_id, "customer_name": customer_name or customer_id, "currency": currency, **values}
        except (TypeError, ValueError):
            issues.append(f"Row {row_number} skipped: invalid or negative values")
            continue

        identity = tuple(normalized[field] for field in REQUIRED_FIELDS) + (currency,)
        if identity in seen:
            issues.append(f"Row {row_number} skipped: duplicate row")
            continue
        seen.add(identity)
        rows.append(normalized)
    if not rows:
        raise ValueError("CSV contains no valid customer rows")
    return rows, issues


def analyze_customers(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        raise ValueError("At least one customer row is required")
    if len(rows) > settings.max_csv_rows:
        raise ValueError(f"Customer data exceeds the {settings.max_csv_rows:,}-row limit")
    grouped: dict[str, dict[str, Any]] = {}
    currencies: set[str] = set()
    for row_number, row in enumerate(rows, start=1):
        customer_id = str(row.get("customer_id", "")).strip()
        if not customer_id:
            raise ValueError(f"Customer row {row_number} is missing customer_id")
        try:
            values = {field: _number(row.get(field, 0) or 0) for field in NUMERIC_FIELDS}
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Customer row {row_number} has invalid numeric values") from exc
        if any(value < 0 for value in values.values()):
            raise ValueError(f"Customer row {row_number} has negative financial or usage values")
        currency = str(row.get(CURRENCY_FIELD, "USD") or "USD").strip().upper()
        if not re.fullmatch(r"[A-Z]{3}", currency) or currency not in SUPPORTED_CURRENCIES:
            raise ValueError(f"Customer row {row_number} has an invalid ISO currency code")
        currencies.add(currency)
        if len(currencies) > 1:
            raise ValueError("A single analysis must use one currency; convert or split mixed-currency data before upload")
        if customer_id not in grouped:
            grouped[customer_id] = {"customer_id": customer_id, "customer_name": row.get("customer_name") or customer_id, "currency": currency,
                                    **{field: 0.0 for field in NUMERIC_FIELDS}}
        target = grouped[customer_id]
        for field in NUMERIC_FIELDS:
            target[field] = _safe_sum((target[field], values[field]))

    customers = []
    for row in grouped.values():
        variable_costs = _safe_sum(row[field] for field in COST_FIELDS)
        margin = _finite(row["revenue"] - variable_costs)
        revenue = row["revenue"]
        usage = row["usage_units"]
        ratio = _safe_ratio(variable_costs, revenue) if revenue > 0 else None
        margin_pct = _finite(_safe_ratio(margin, revenue) * 100) if revenue > 0 else None
        customers.append({
            **row,
            "total_variable_cost": _rounded(variable_costs, 2),
            "contribution_margin": _rounded(margin, 2),
            "contribution_margin_pct": _rounded(margin_pct, 2) if margin_pct is not None else None,
            "cost_per_usage_unit": _rounded(_safe_ratio(variable_costs, usage), 4) if usage > 0 else None,
            "revenue_per_usage_unit": _rounded(_safe_ratio(revenue, usage), 4) if usage > 0 else None,
            "cost_to_revenue_ratio": _rounded(ratio, 4) if ratio is not None else None,
            "classification": "loss-making" if margin < 0 else "low-margin" if margin_pct is not None and margin_pct < 20 else "profitable",
        })

    revenue = _safe_sum(customer["revenue"] for customer in customers)
    costs = _safe_sum(customer["total_variable_cost"] for customer in customers)
    margin = _finite(revenue - costs)
    return {
        "currency": next(iter(currencies), "USD"),
        "customers": customers,
        "summary": {
            "customer_count": len(customers),
            "currency": next(iter(currencies), "USD"),
            "total_revenue": _rounded(revenue, 2),
            "total_variable_cost": _rounded(costs, 2),
            "contribution_margin": _rounded(margin, 2),
            "contribution_margin_pct": _rounded(_finite(_safe_ratio(margin, revenue) * 100), 2) if revenue else None,
        },
    }


def detect_margin_leakage(customers: list[dict[str, Any]]) -> list[dict[str, str]]:
    insights: list[dict[str, str]] = []
    usage_values = [row["usage_units"] for row in customers]
    high_usage_cutoff = sorted(usage_values)[max(0, math.ceil(0.75 * len(usage_values)) - 1)] if usage_values else 0
    category_costs = defaultdict(float)
    currency = customers[0].get("currency", "USD") if customers else "USD"
    for customer in customers:
        for field in COST_FIELDS:
            category_costs[field] = _safe_sum((category_costs[field], customer[field]))
        name = customer["customer_name"]
        if customer["contribution_margin"] < 0:
            insights.append({"type": "negative_margin", "customer_id": customer["customer_id"], "message": f"{name} has a negative contribution margin of {currency} {abs(customer['contribution_margin']):,.2f}."})
        if customer["cost_to_revenue_ratio"] is not None and customer["cost_to_revenue_ratio"] > 0.8:
            insights.append({"type": "high_cost_ratio", "customer_id": customer["customer_id"], "message": f"{name} variable costs are {customer['cost_to_revenue_ratio'] * 100:.0f}% of revenue."})
        if customer["usage_units"] >= high_usage_cutoff and customer["contribution_margin_pct"] is not None and customer["contribution_margin_pct"] < 20:
            insights.append({"type": "high_usage_low_margin", "customer_id": customer["customer_id"], "message": f"{name} combines high usage with a contribution margin below 20%."})
    ranked_categories = sorted(category_costs.items(), key=lambda item: item[1], reverse=True)
    for rank, (category, amount) in enumerate(ranked_categories, start=1):
        if amount > 0:
            label = "largest" if rank == 1 else f"#{rank}"
            insights.append({"type": "cost_category", "customer_id": "", "message": f"{category.replace('_', ' ').title()} is the {label} cost category at {currency} {amount:,.2f}."})
    return insights


def calculate_unit_economics(customer: dict[str, Any]) -> dict[str, float | str | None]:
    result = analyze_customers([customer])["customers"][0]
    return {"currency": result["currency"], **{
        key: result[key] for key in ("revenue_per_usage_unit", "cost_per_usage_unit", "contribution_margin", "contribution_margin_pct")
    }}


def simulate_pricing(customers: list[dict[str, Any]], price_increase_pct: float) -> dict[str, Any]:
    if not math.isfinite(price_increase_pct) or not 0 <= price_increase_pct <= 500:
        raise ValueError("price_increase_pct must be between 0 and 500")
    if not customers:
        raise ValueError("At least one customer is required")
    validated = analyze_customers(customers)["customers"]
    factor = 1 + price_increase_pct / 100
    current_revenue = _safe_sum(customer["revenue"] for customer in validated)
    costs = _safe_sum(customer["total_variable_cost"] for customer in validated)
    projected_revenue = _finite(current_revenue * factor)
    projected_margin = _finite(projected_revenue - costs)
    return {
        "currency": validated[0]["currency"],
        "price_increase_pct": price_increase_pct,
        "current_revenue": _rounded(current_revenue, 2),
        "projected_revenue": _rounded(projected_revenue, 2),
        "current_contribution_margin": _rounded(_finite(current_revenue - costs), 2),
        "projected_contribution_margin": _rounded(projected_margin, 2),
        "projected_contribution_margin_pct": _rounded(_finite(_safe_ratio(projected_margin, projected_revenue) * 100), 2) if projected_revenue else None,
        "assumption": "Usage and variable costs remain constant; customer churn and demand elasticity are not modeled.",
    }
