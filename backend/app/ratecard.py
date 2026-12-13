"""Rate card: price an LLM call from its token counts, so the vendor can send tokens instead of dollars.

A call may carry `llm_usage` ({provider, model, input_tokens, output_tokens, cached_input_tokens}). `input_tokens`
is the non-cached input. If `costs.llm` is absent it is filled from the company's rate card; an unknown model is
rejected with a clear message. The token counts are kept on the call under `attributes.llm_usage`.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.models import RateCard

PROVIDER_RE = re.compile(r"^[a-z][a-z0-9_]{0,29}$")
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}$")
MAX_TOKENS = 100_000_000


class LlmUsage(BaseModel):
    provider: str = Field(pattern=PROVIDER_RE.pattern)
    model: str = Field(pattern=MODEL_RE.pattern)
    input_tokens: int = Field(ge=0, le=MAX_TOKENS)
    output_tokens: int = Field(ge=0, le=MAX_TOKENS)
    cached_input_tokens: int = Field(default=0, ge=0, le=MAX_TOKENS)


def price_micros(card: RateCard, usage: LlmUsage) -> int:
    """Cost in micros: tokens x micros-per-million / 1,000,000, rounded half up."""
    cached_rate = card.cached_input_micros_per_million
    if cached_rate is None:
        cached_rate = card.input_micros_per_million
    total = (usage.input_tokens * card.input_micros_per_million
             + usage.output_tokens * card.output_micros_per_million
             + usage.cached_input_tokens * cached_rate)
    return int((Decimal(total) / Decimal(1_000_000)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def resolve_llm_usage(db: Session, tenant_id: str, raw: dict, *, component: str = "llm") -> dict:
    """The record with `costs[component]` filled from its `llm_usage`; a record without `llm_usage` is returned as is.
    Raises ValueError (shown to the sender as a rejection) for a bad usage block or an unknown model."""
    if not isinstance(raw, dict) or "llm_usage" not in raw:
        return raw
    try:
        usage = LlmUsage.model_validate(raw["llm_usage"])
    except Exception:
        raise ValueError("llm_usage must have provider, model, input_tokens and output_tokens") from None
    card = db.get(RateCard, (tenant_id, usage.provider, usage.model))
    if card is None:
        raise ValueError(f"no rate for {usage.provider}/{usage.model}: add it under Settings > Costs")
    out = {k: v for k, v in raw.items() if k != "llm_usage"}
    costs = dict(out.get("costs") or {})
    if component not in costs:
        costs[component] = f"{price_micros(card, usage) / 1_000_000:.6f}"
    out["costs"] = costs
    attrs = dict(out.get("attributes") or {})
    attrs["llm_usage"] = usage.model_dump()
    out["attributes"] = attrs
    return out
