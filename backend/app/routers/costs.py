"""Settings > Costs: the rate card (token prices) and read-only provider connections with a drift check."""

import json
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import provider_costs
from app.audit import record_audit
from app.clock import get_now
from app.crypto import SecretKeyMissing, SecretUnreadable, decrypt_secret, encrypt_secret
from app.database import get_db
from app.deps import Principal, current_principal, require_finance_admin
from app.models import Call, ProviderConnection, RateCard
from app.money import parse_usd_to_micros
from app.ratecard import MODEL_RE, PROVIDER_RE

router = APIRouter()
MAX_RATE_ROWS = 100


class RateIn(BaseModel):
    provider: str = Field(pattern=PROVIDER_RE.pattern)
    model: str = Field(pattern=MODEL_RE.pattern)
    input_per_million_usd: str
    output_per_million_usd: str
    cached_input_per_million_usd: str | None = None


def _micros(value: str, label: str) -> int:
    try:
        micros = parse_usd_to_micros(value)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"{label}: {exc}") from None
    if micros < 0 or micros > 1_000_000_000:
        raise HTTPException(status_code=422, detail=f"{label} must be between $0 and $1,000 per million tokens")
    return micros


def _usd(micros: int | None) -> str | None:
    return None if micros is None else f"{micros / 1_000_000:.6f}".rstrip("0").rstrip(".")


def _rate_item(r: RateCard) -> dict:
    return {"provider": r.provider, "model": r.model, "input_per_million_usd": _usd(r.input_micros_per_million),
            "output_per_million_usd": _usd(r.output_micros_per_million),
            "cached_input_per_million_usd": _usd(r.cached_input_micros_per_million)}


@router.get("/api/v1/rates")
def list_rates(principal: Principal = Depends(current_principal), db: Session = Depends(get_db)):
    rows = db.scalars(select(RateCard).where(RateCard.tenant_id == principal.tenant_id)
                      .order_by(RateCard.provider, RateCard.model)).all()
    return {"rates": [_rate_item(r) for r in rows]}


@router.put("/api/v1/rates")
def put_rate(body: RateIn, principal: Principal = Depends(require_finance_admin), db: Session = Depends(get_db)):
    tid = principal.tenant_id
    card = db.get(RateCard, (tid, body.provider, body.model))
    if card is None:
        count = len(db.scalars(select(RateCard.model).where(RateCard.tenant_id == tid)).all())
        if count >= MAX_RATE_ROWS:
            raise HTTPException(status_code=409, detail=f"At most {MAX_RATE_ROWS} rates")
        card = RateCard(tenant_id=tid, provider=body.provider, model=body.model, input_micros_per_million=0,
                        output_micros_per_million=0)
        db.add(card)
    card.input_micros_per_million = _micros(body.input_per_million_usd, "input price")
    card.output_micros_per_million = _micros(body.output_per_million_usd, "output price")
    card.cached_input_micros_per_million = (
        _micros(body.cached_input_per_million_usd, "cached input price") if body.cached_input_per_million_usd else None)
    card.updated_at = datetime.now(timezone.utc)
    record_audit(db, tenant_id=tid, actor=principal.actor, actor_kind=principal.kind, action="rate.set",
                 subject_type="rate_card", subject_id=f"{body.provider}/{body.model}", details={})
    db.commit()
    return _rate_item(card)


@router.delete("/api/v1/rates/{provider}/{model:path}")
def delete_rate(provider: str, model: str, principal: Principal = Depends(require_finance_admin),
                db: Session = Depends(get_db)):
    card = db.get(RateCard, (principal.tenant_id, provider, model))
    if card is None:
        raise HTTPException(status_code=404, detail="Rate not found")
    db.delete(card)
    record_audit(db, tenant_id=principal.tenant_id, actor=principal.actor, actor_kind=principal.kind,
                 action="rate.delete", subject_type="rate_card", subject_id=f"{provider}/{model}", details={})
    db.commit()
    return {"deleted": True}


# --- provider connections ---------------------------------------------------------------------------------

class ProviderKeyIn(BaseModel):
    admin_key: str = Field(min_length=8, max_length=400)


def _check_provider(provider: str) -> None:
    if provider not in provider_costs.PROVIDERS:
        raise HTTPException(status_code=404, detail="Unknown provider. Supported: " + ", ".join(provider_costs.PROVIDERS))


@router.get("/api/v1/providers")
def list_providers(principal: Principal = Depends(current_principal), db: Session = Depends(get_db)):
    connected = {c.provider for c in db.scalars(
        select(ProviderConnection).where(ProviderConnection.tenant_id == principal.tenant_id))}
    return {"providers": [{"provider": p, "connected": p in connected} for p in provider_costs.PROVIDERS]}


@router.put("/api/v1/providers/{provider}")
def connect_provider(provider: str, body: ProviderKeyIn, principal: Principal = Depends(require_finance_admin),
                     db: Session = Depends(get_db), now: datetime = Depends(get_now)):
    _check_provider(provider)
    key = body.admin_key.strip()
    try:  # prove the key can read costs before storing it
        provider_costs.FETCHERS[provider](key, now - timedelta(days=1), now)
    except provider_costs.ProviderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    try:
        token = encrypt_secret(key)
    except SecretKeyMissing:
        raise HTTPException(status_code=503, detail="This server can't store provider keys yet (MARGINPULSE_SECRET_KEY is not configured).") from None
    conn = db.get(ProviderConnection, (principal.tenant_id, provider))
    if conn is None:
        db.add(ProviderConnection(tenant_id=principal.tenant_id, provider=provider, encrypted_key=token))
    else:
        conn.encrypted_key = token
    record_audit(db, tenant_id=principal.tenant_id, actor=principal.actor, actor_kind=principal.kind,
                 action="provider.connect", subject_type="provider", subject_id=provider, details={})
    db.commit()
    return {"provider": provider, "connected": True}


@router.delete("/api/v1/providers/{provider}")
def disconnect_provider(provider: str, principal: Principal = Depends(require_finance_admin),
                        db: Session = Depends(get_db)):
    _check_provider(provider)
    conn = db.get(ProviderConnection, (principal.tenant_id, provider))
    if conn is not None:
        db.delete(conn)
        record_audit(db, tenant_id=principal.tenant_id, actor=principal.actor, actor_kind=principal.kind,
                     action="provider.disconnect", subject_type="provider", subject_id=provider, details={})
        db.commit()
    return {"provider": provider, "connected": False}


def _reported(db: Session, tenant_id: str, provider: str, start: datetime, end: datetime) -> tuple[int, int]:
    """(llm cost in micros, calls) the vendor reported for this provider, from calls that carried llm_usage."""
    total = n = 0
    rows = db.execute(select(Call.attributes_json, Call.costs_json, Call.cost_llm_micros).where(
        Call.tenant_id == tenant_id, Call.started_at >= start, Call.started_at < end,
        Call.attributes_json.like('%"llm_usage"%')))
    for attrs, costs, llm_micros in rows:
        try:
            usage = json.loads(attrs).get("llm_usage") or {}
        except (TypeError, ValueError):
            continue
        if usage.get("provider") != provider:
            continue
        n += 1
        total += llm_micros if llm_micros else int((costs or {}).get("llm", 0))
    return total, n


@router.get("/api/v1/providers/drift")
def provider_drift(days: int = Query(30, ge=1, le=90), principal: Principal = Depends(current_principal),
                   db: Session = Depends(get_db), now: datetime = Depends(get_now)):
    """Reported (what vendors sent as llm_usage) against what each connected provider says it billed."""
    start = now - timedelta(days=days)
    out = []
    conns = db.scalars(select(ProviderConnection).where(ProviderConnection.tenant_id == principal.tenant_id)).all()
    for conn in conns:
        reported, calls = _reported(db, principal.tenant_id, conn.provider, start, now)
        row = {"provider": conn.provider, "days": days, "reported_micros": reported, "reported_calls": calls,
               "provider_micros": None, "drift_micros": None, "drift_pct": None, "error": None}
        try:
            key = decrypt_secret(conn.encrypted_key)
            billed = provider_costs.FETCHERS[conn.provider](key, start, now)
            row["provider_micros"] = billed
            row["drift_micros"] = billed - reported
            row["drift_pct"] = round((billed - reported) * 100 / billed, 1) if billed else None
        except (provider_costs.ProviderError, SecretUnreadable, SecretKeyMissing) as exc:
            row["error"] = str(exc)
        out.append(row)
    return {"providers": out}
