"""Per-tenant Stripe gateway resolution (self-serve spec §3).

- A tenant with a stored key gets a gateway on that key, and only on that key.
- A seeded tenant without one (Aurva), or an id with no tenant row, gets the platform key, exactly as before.
- Any other tenant without a key (self-serve) gets no gateway: never the platform key. Stripe routes answer 409.

The decrypted key exists only long enough to build the gateway; logs carry the tenant id and exception type only.
"""

import logging
from dataclasses import dataclass

from fastapi import Depends, HTTPException
from sqlalchemy.orm import Session

from app import stripe_gateway
from app.crypto import SecretKeyMissing, SecretUnreadable, decrypt_secret
from app.database import get_db
from app.deps import Principal, current_principal
from app.models import Tenant
from app.stripe_gateway import StripeGateway

log = logging.getLogger(__name__)

NOT_CONFIGURED = "Stripe is not configured"
CONNECT_FIRST = "Connect Stripe first"
RECONNECT = "Reconnect Stripe: the stored key can no longer be read."


@dataclass(frozen=True)
class Unavailable:
    """Why a tenant has no gateway right now: the HTTP answer, and a log-safe reason (never a key or error text)."""
    status: int
    detail: str
    reason: str
    error_type: str | None = None  # set when a stored key can't be decrypted (rotated or missing secret)


def resolve_gateway(db: Session, tenant_id: str) -> StripeGateway | Unavailable:
    """The tenant's gateway, or why it has none. Never logs: the worker resolves every tenant on every tick and logs
    a skipped tenant once itself; request handlers log through `require_gateway`."""
    tenant = db.get(Tenant, tenant_id)
    if tenant is not None and tenant.stripe_key_enc:
        try:
            api_key = decrypt_secret(tenant.stripe_key_enc)
        except (SecretUnreadable, SecretKeyMissing) as exc:  # a missing secret is misconfiguration: still never
            error = type(exc).__name__                       # the platform key
            status, detail = (409, RECONNECT) if isinstance(exc, SecretUnreadable) else (503, NOT_CONFIGURED)
            return Unavailable(status, detail, f"its stored Stripe key can't be read ({error})", error)
        return stripe_gateway.build_gateway(api_key)
    if tenant is not None and tenant.source != "seeded":  # fail closed: only seeded tenants share the platform key
        return Unavailable(409, CONNECT_FIRST, "no Stripe key connected")
    gateway = stripe_gateway.platform_gateway()
    if gateway is None:
        return Unavailable(503, NOT_CONFIGURED, "the platform Stripe key (STRIPE_SECRET_KEY) is not configured")
    return gateway


def require_gateway(db: Session, tenant_id: str) -> StripeGateway:
    """The tenant's gateway, or an HTTPException carrying the answer a Stripe-dependent action gives instead."""
    got = resolve_gateway(db, tenant_id)
    if isinstance(got, Unavailable):
        if got.error_type is not None:
            log.warning("Stored Stripe key of tenant %s can't be read (%s)", tenant_id, got.error_type)
        raise HTTPException(status_code=got.status, detail=got.detail)
    return got


def gateway_for_tenant(db: Session, tenant_id: str) -> StripeGateway | None:
    """The tenant's gateway, or None when it has none (self-serve without a key, unreadable key, no platform key)."""
    try:
        return require_gateway(db, tenant_id)
    except HTTPException:
        return None


def get_optional_gateway(principal: Principal = Depends(current_principal),
                         db: Session = Depends(get_db)) -> StripeGateway | None:
    """FastAPI dependency: the principal's tenant gateway, or None."""
    return gateway_for_tenant(db, principal.tenant_id)


def get_gateway(principal: Principal = Depends(current_principal), db: Session = Depends(get_db)) -> StripeGateway:
    """FastAPI dependency: the principal's tenant gateway; 409 for a self-serve tenant without a usable key, 503
    for a seeded tenant when the platform key isn't configured."""
    return require_gateway(db, principal.tenant_id)


def get_platform_gateway() -> StripeGateway | None:
    """FastAPI dependency for the Stripe webhook (unauthenticated, platform account): the platform gateway or None."""
    return stripe_gateway.platform_gateway()
