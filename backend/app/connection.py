"""Connect / disconnect a company's own Stripe test key (self-serve spec §3).

The key is validated, encrypted and stored; it never appears in a return value, log line, error or audit detail.
"""

import logging
import re
from datetime import datetime

import stripe
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app import stripe_gateway
from app.audit import record_audit
from app.crypto import SecretKeyMissing, encrypt_secret
from app.deps import Principal
from app.models import Tenant
from app.stripe_gateway import AccountUnavailable, InvalidStripeKey

LIVE_REJECTED = "MarginPulse only accepts test-mode keys."
MALFORMED = "Paste a Stripe secret key (sk_test_…) or restricted key (rk_test_…)."
REJECTED = "Stripe rejected this key."
FALLBACK_NAME = "Stripe account"
SEEDED_REFUSED = "The demo company uses the platform Stripe account."
UNANSWERED = "Stripe didn't answer. Try again."

log = logging.getLogger(__name__)
_KEY = re.compile(r"(sk|rk)_test_[A-Za-z0-9]{10,}")


def _tenant(db: Session, tenant_id: str) -> Tenant:
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail="Company not found")
    return tenant


def _unanswered(tenant_id: str, exc: Exception) -> None:
    """Stripe couldn't answer (connection, rate limit, API error): 502 with fixed copy. Logged by type only, since
    Stripe's message can echo the masked key."""
    log.warning("Stripe didn't answer the key check of tenant %s (%s)", tenant_id, type(exc).__name__)
    raise HTTPException(status_code=502, detail=UNANSWERED) from None


def connect_stripe(db: Session, *, principal: Principal, api_key: str, account_label: str | None,
                   now: datetime) -> dict:
    tenant = _tenant(db, principal.tenant_id)
    if tenant.source == "seeded":  # ruling S-3: a stray click must never move the demo off the platform key
        raise HTTPException(status_code=409, detail=SEEDED_REFUSED)
    key = (api_key or "").strip()
    if "_live_" in key:
        raise HTTPException(status_code=400, detail=LIVE_REJECTED)
    if not _KEY.fullmatch(key):
        raise HTTPException(status_code=400, detail=MALFORMED)
    gateway = stripe_gateway.build_gateway(key)
    label = (account_label or "").strip() or None
    try:
        summary = gateway.account_summary()
        account_id, account_name = summary["id"], summary.get("name") or label or FALLBACK_NAME
        livemode = bool(summary.get("livemode"))
    except AccountUnavailable:  # restricted key without account read: prove the key works another way
        try:
            gateway.check_access()
        except InvalidStripeKey:
            raise HTTPException(status_code=400, detail=REJECTED) from None
        except AccountUnavailable:
            raise HTTPException(status_code=400, detail=REJECTED) from None
        except stripe.StripeError as exc:
            _unanswered(tenant.id, exc)
        account_id, account_name, livemode = None, label or FALLBACK_NAME, False
    except InvalidStripeKey:
        raise HTTPException(status_code=400, detail=REJECTED) from None
    except stripe.StripeError as exc:  # network, rate limit, Stripe 5xx: not the key's fault
        _unanswered(tenant.id, exc)
    if livemode:
        raise HTTPException(status_code=400, detail=LIVE_REJECTED)

    try:
        tenant.stripe_key_enc = encrypt_secret(key)
    except SecretKeyMissing:
        log.error("Can't store the Stripe key of tenant %s: MARGINPULSE_SECRET_KEY is missing or invalid", tenant.id)
        raise HTTPException(status_code=503, detail="This server can't store Stripe keys yet (MARGINPULSE_SECRET_KEY "
                            "is not configured). Ask the operator to set it.") from None
    tenant.stripe_account_id = account_id
    tenant.stripe_account_name = account_name
    tenant.stripe_connected_at = now
    tenant.event_cursor = f"{int(now.timestamp())}:"
    record_audit(db, tenant_id=tenant.id, actor=principal.actor, actor_kind=principal.kind,
                 action="stripe.connected", subject_type="tenant", subject_id=tenant.id,
                 details={"account_id": account_id, "account_name": account_name})
    db.commit()
    return {"account_id": account_id, "account_name": account_name, "connected_at": now}


def disconnect_stripe(db: Session, *, principal: Principal) -> None:
    tenant = _tenant(db, principal.tenant_id)
    tenant.stripe_key_enc = None
    tenant.stripe_account_id = None
    tenant.stripe_account_name = None
    tenant.stripe_connected_at = None
    tenant.event_cursor = None
    record_audit(db, tenant_id=tenant.id, actor=principal.actor, actor_kind=principal.kind,
                 action="stripe.disconnected", subject_type="tenant", subject_id=tenant.id, details={})
    db.commit()


def connection_status(db: Session, tenant_id: str) -> dict:
    tenant = _tenant(db, tenant_id)
    connected = bool(tenant.stripe_key_enc)
    return {"connected": connected,
            "account_id": tenant.stripe_account_id if connected else None,
            "account_name": tenant.stripe_account_name if connected else None,
            "connected_at": tenant.stripe_connected_at if connected else None}
