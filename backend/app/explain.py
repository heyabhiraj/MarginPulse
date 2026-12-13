"""Plain-language "Explain this margin", written by Gemini from numbers MarginPulse already holds.

Gemini only explains; it never produces the numbers, and nothing it says changes a deal, an invoice or a price.
Only aggregates go out: no customer name, id or call data, just cost per unit by component, price, margin and floor.
"""

from __future__ import annotations

import httpx

from app.config import settings

ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
TIMEOUT_SECONDS = 10.0


class ExplainUnavailable(Exception):
    """No key configured, or Gemini could not answer in time."""


def _usd(micros: int | None) -> str | None:
    return None if micros is None else f"${micros / 1_000_000:.4f}"


def _pct(bps: int | None) -> str | None:
    return None if bps is None else f"{bps / 100:.1f}%"


def build_facts(*, snap, policy, basis_micros_per_unit: int, min_price_micros: int, unit_name: str) -> dict:
    """The only data sent to Gemini. The customer is "this customer"."""
    mix = {k: _usd(v) for k, v in sorted(snap.cost_mix_micros_per_min.items(), key=lambda kv: -kv[1])}
    return {
        "unit": unit_name,
        "status": snap.status,
        "margin": _pct(snap.margin_bps),
        "margin_floor": _pct(policy.floor_bps),
        "price_per_unit": _usd(snap.price_micros_per_min),
        "cost_per_unit": _usd(snap.cost_micros_per_min),
        "cost_per_unit_by_component": mix,
        "units_this_period": snap.minutes,
        "trailing_30_day_cost_per_unit": _usd(basis_micros_per_unit),
        "lowest_price_that_keeps_the_floor": _usd(min_price_micros),
        "enforcement_mode": policy.enforcement_mode,
    }


def build_prompt(facts: dict) -> str:
    lines = "\n".join(f"- {k}: {v}" for k, v in facts.items())
    return (
        "You explain one customer's profit margin to a finance manager at a usage-billed AI company.\n"
        "Use ONLY the numbers below. Do not invent figures, names or causes you cannot see in the numbers.\n"
        "Write 2 to 4 short plain sentences: where the customer stands against the margin floor, which cost "
        "component drives their cost, and one practical next step (for example a price or a discount limit "
        "using the lowest price that keeps the floor). No headings, no bullet points.\n\n"
        f"Numbers:\n{lines}\n"
    )


def generate(prompt: str) -> str:
    """One Gemini call. Raises ExplainUnavailable on a missing key, a timeout, an HTTP error or an empty answer."""
    if not settings.gemini_api_key:
        raise ExplainUnavailable("not_configured")
    try:
        r = httpx.post(
            ENDPOINT.format(model=settings.gemini_model),
            headers={"x-goog-api-key": settings.gemini_api_key, "Content-Type": "application/json"},
            json={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.2, "maxOutputTokens": 300}},
            timeout=TIMEOUT_SECONDS,
        )
        r.raise_for_status()
        parts = r.json()["candidates"][0]["content"]["parts"]
        text = "".join(p.get("text", "") for p in parts).strip()
    except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
        raise ExplainUnavailable("upstream_failed") from exc
    if not text:
        raise ExplainUnavailable("empty")
    return text
