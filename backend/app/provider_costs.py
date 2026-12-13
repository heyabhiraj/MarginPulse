"""Read-only cost reports from a model provider's admin API, to check what a vendor reported.

OpenAI: GET /v1/organization/costs (an admin key; amounts are dollars). Anthropic: GET /v1/organizations/cost_report
(an Admin API key; amounts are cents as decimal strings). Both are daily buckets for the whole organization (or
project / workspace), not per call or per end customer, so they check totals only. Gemini has no equivalent report
API here; its usage comes through Google Cloud billing and is not connected.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import httpx

TIMEOUT_SECONDS = 15.0
MAX_PAGES = 10
PROVIDERS = ("openai", "anthropic")


class ProviderError(Exception):
    """A readable reason a provider's report could not be fetched."""


def _get(url: str, *, headers: dict, params: dict) -> dict:
    try:
        r = httpx.get(url, headers=headers, params=params, timeout=TIMEOUT_SECONDS)
    except httpx.HTTPError:
        raise ProviderError("Couldn't reach the provider. Try again in a moment.") from None
    if r.status_code in (401, 403):
        raise ProviderError("The provider rejected this key. It must be an admin key with permission to read costs.")
    if r.status_code >= 400:
        raise ProviderError(f"The provider answered {r.status_code}.")
    try:
        return r.json()
    except ValueError:
        raise ProviderError("The provider sent an unreadable answer.") from None


def _to_micros(dollars: Decimal) -> int:
    return int((dollars * 1_000_000).to_integral_value())


def fetch_openai(key: str, start: datetime, end: datetime) -> int:
    """Total cost in micros of USD over [start, end)."""
    total = Decimal(0)
    page = None
    for _ in range(MAX_PAGES):
        params = {"start_time": int(start.timestamp()), "end_time": int(end.timestamp()),
                  "bucket_width": "1d", "limit": 180}
        if page:
            params["page"] = page
        body = _get("https://api.openai.com/v1/organization/costs", headers={"Authorization": f"Bearer {key}"},
                    params=params)
        for bucket in body.get("data", []):
            for result in bucket.get("results", []):
                amount = result.get("amount") or {}
                total += Decimal(str(amount.get("value", 0)))
        page = body.get("next_page") if body.get("has_more") else None
        if not page:
            break
    return _to_micros(total)


def fetch_anthropic(key: str, start: datetime, end: datetime) -> int:
    """Total cost in micros of USD over [start, end). Amounts are cents, so divide by 100."""
    total_cents = Decimal(0)
    page = None
    for _ in range(MAX_PAGES):
        params = {"starting_at": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                  "ending_at": end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "limit": 31}
        if page:
            params["page"] = page
        body = _get("https://api.anthropic.com/v1/organizations/cost_report",
                    headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, params=params)
        for bucket in body.get("data", []):
            for result in bucket.get("results", []):
                total_cents += Decimal(str(result.get("amount", 0)))
        page = body.get("next_page") if body.get("has_more") else None
        if not page:
            break
    return _to_micros(total_cents / 100)


FETCHERS = {"openai": fetch_openai, "anthropic": fetch_anthropic}
