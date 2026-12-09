import asyncio
import hashlib
import json
import logging
import re
import secrets
import threading
import time
import uuid
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from alembic import command
from alembic.config import Config
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.analytics import analyze_customers, detect_margin_leakage, parse_customer_csv, simulate_pricing
from app.billing import PRICES, configured_api_key, flush_meter_outbox, hash_api_key, record_usage, request_fingerprint
from app.config import settings
from app.database import SessionLocal, get_db
from app.models import APIRateLimitBucket, APIKey, Analysis, BillingEvent, DashboardUser, StripeCustomer, TenantBilling, UsageEvent
from app.schemas import APIKeyCreateRequest, DashboardLoginRequest, LeakageReportRequest, PricingSimulationRequest
from app.security import SESSION_MAX_AGE, create_dashboard_session, hash_password, verify_dashboard_session, verify_password

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
last_rate_cleanup = 0.0
checkout_customer_lock = threading.Lock()


def increment_rate_limit_bucket(db: Session, client_hash: str, window_start: int) -> int:
    dialect = db.get_bind().dialect.name
    insert = pg_insert if dialect == "postgresql" else sqlite_insert
    statement = insert(APIRateLimitBucket).values(
        client_hash=client_hash, window_start=window_start, request_count=1,
    ).on_conflict_do_update(
        index_elements=[APIRateLimitBucket.client_hash, APIRateLimitBucket.window_start],
        set_={"request_count": APIRateLimitBucket.request_count + 1},
    ).returning(APIRateLimitBucket.request_count)
    return db.scalar(statement)


def initialize_database() -> None:
    if settings.auto_migrate:
        alembic_config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
        alembic_config.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "migrations"))
        command.upgrade(alembic_config, "head")
    with SessionLocal() as db:
        key_hash = hash_api_key(configured_api_key())
        if not db.scalar(select(APIKey).where(APIKey.key_hash == key_hash)):
            db.add(APIKey(customer_id=settings.demo_customer_id, key_hash=key_hash, name="Demo API key"))
        owner_email = settings.demo_email.lower()
        demo_user = db.scalar(select(DashboardUser).where(DashboardUser.email == owner_email))
        if demo_user:
            demo_user.customer_id = settings.demo_customer_id
            demo_user.role = "finance_admin"
            demo_user.password_hash = hash_password(settings.demo_password)
        else:
            db.add(DashboardUser(customer_id=settings.demo_customer_id, email=owner_email, role="finance_admin",
                                 password_hash=hash_password(settings.demo_password)))
        if settings.app_env == "development":
            sales_email = settings.demo_sales_email.lower()
            sales_user = db.scalar(select(DashboardUser).where(DashboardUser.email == sales_email))
            if sales_user:
                sales_user.customer_id = settings.demo_customer_id
                sales_user.role = "deal_desk"
                sales_user.password_hash = hash_password(settings.demo_sales_password)
            else:
                db.add(DashboardUser(customer_id=settings.demo_customer_id, email=sales_email, role="deal_desk",
                                     password_hash=hash_password(settings.demo_sales_password)))
        db.commit()


async def meter_worker() -> None:
    while True:
        await asyncio.sleep(30)
        try:
            with SessionLocal() as db:
                flush_meter_outbox(db)
        except Exception:
            logger.exception("Meter outbox processing failed")


@asynccontextmanager
async def lifespan(_: FastAPI):
    initialize_database()
    worker = asyncio.create_task(meter_worker())
    yield
    worker.cancel()
    with suppress(asyncio.CancelledError):
        await worker


app = FastAPI(title="MarginPulse API", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.dashboard_origin],
    allow_credentials=True,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "X-API-Key", "Idempotency-Key", "X-Request-ID"],
)


@app.middleware("http")
async def request_context(request: Request, call_next):
    global last_rate_cleanup
    supplied_request_id = request.headers.get("X-Request-ID", "")
    request_id = supplied_request_id if re.fullmatch(r"[A-Za-z0-9._:-]{1,100}", supplied_request_id) else str(uuid.uuid4())
    request.state.request_id = request_id
    if request.url.path.startswith("/api/v1/") and request.url.path != "/api/v1/billing/webhook":
        client = request.client.host if request.client else "unknown"
        current_window = int(time.time() // 60)
        with SessionLocal() as db:
            session_token = request.cookies.get("marginpulse_session")
            principal = verify_dashboard_session(session_token) if session_token else None
            supplied_key = request.headers.get("X-API-Key")
            if not principal and supplied_key:
                api_key = db.scalar(select(APIKey).where(
                    APIKey.key_hash == hash_api_key(supplied_key),
                    APIKey.revoked_at.is_(None),
                ))
                principal = api_key.customer_id if api_key else None
            client_hash = hashlib.sha256((f"tenant:{principal}" if principal else f"ip:{client}").encode("utf-8")).hexdigest()
            request_count = increment_rate_limit_bucket(db, client_hash, current_window)
            now = time.time()
            if now - last_rate_cleanup >= 60:
                db.execute(delete(APIRateLimitBucket).where(APIRateLimitBucket.window_start < current_window - 2))
                last_rate_cleanup = now
            db.commit()
        limit = 10 if request.url.path == "/api/v1/auth/login" else settings.rate_limit_per_minute
        if request_count > limit:
            return JSONResponse(
                status_code=429,
                content={"error": {"code": "rate_limit_exceeded", "message": "Request limit exceeded", "request_id": request_id}},
                headers={"X-Request-ID": request_id, "Retry-After": "60"},
            )
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    return response


@app.exception_handler(HTTPException)
async def structured_http_error(request: Request, exc: HTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        headers=exc.headers,
        content={"error": {"code": "request_error", "message": exc.detail, "request_id": getattr(request.state, "request_id", None)}},
    )


@app.exception_handler(RequestValidationError)
async def structured_validation_error(request: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=422,
        content={"error": {"code": "validation_error", "message": "Request validation failed", "details": jsonable_encoder(exc.errors()),
                           "request_id": getattr(request.state, "request_id", None)}},
    )


def authenticate(
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    db: Session = Depends(get_db),
) -> str:
    if x_api_key:
        key = db.scalar(select(APIKey).where(APIKey.key_hash == hash_api_key(x_api_key), APIKey.revoked_at.is_(None)))
        if key:
            return key.customer_id
    token = request.cookies.get("marginpulse_session")
    customer_id = verify_dashboard_session(token) if token else None
    user = db.scalar(select(DashboardUser).where(DashboardUser.customer_id == customer_id)) if customer_id else None
    if user and verify_dashboard_session(token, user.session_version):
        return user.customer_id
    raise HTTPException(status_code=401, detail="A valid API key or dashboard session is required")


def require_dashboard_user(request: Request, db: Session) -> DashboardUser:
    token = request.cookies.get("marginpulse_session")
    customer_id = verify_dashboard_session(token) if token else None
    user = db.scalar(select(DashboardUser).where(DashboardUser.customer_id == customer_id)) if customer_id else None
    if not user or not verify_dashboard_session(token, user.session_version):
        raise HTTPException(status_code=401, detail="A valid dashboard session is required")
    return user


def require_idempotency(value: str | None) -> str:
    if not value or not value.strip() or len(value) > 255:
        raise HTTPException(status_code=400, detail="Idempotency-Key header is required (maximum 255 characters)")
    return value


def existing_usage(db: Session, customer_id: str, key: str, operation_type: str, request_hash: str) -> UsageEvent | None:
    event = db.scalar(select(UsageEvent).where(UsageEvent.customer_id == customer_id, UsageEvent.idempotency_key == key))
    if event and event.operation_type != operation_type:
        raise HTTPException(status_code=409, detail="Idempotency-Key was already used for a different operation")
    if event and event.request_hash != "legacy" and event.request_hash != request_hash:
        raise HTTPException(status_code=409, detail="Idempotency-Key was already used with a different request")
    return event


def decode_result(event: UsageEvent) -> dict:
    return json.loads(event.result_json)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/api/v1/auth/login")
def dashboard_login(body: DashboardLoginRequest, db: Session = Depends(get_db)):
    user = db.scalar(select(DashboardUser).where(DashboardUser.email == body.email.strip().lower()))
    if not user or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    session_token = create_dashboard_session(user.customer_id, user.session_version)
    result = JSONResponse({"user": {"email": user.email, "customer_id": user.customer_id}})
    result.set_cookie(
        "marginpulse_session", session_token, max_age=SESSION_MAX_AGE, httponly=True,
        secure=settings.cookie_secure, samesite="lax", path="/api/v1",
    )
    return result


@app.get("/api/v1/auth/me")
def dashboard_identity(request: Request, db: Session = Depends(get_db)):
    token = request.cookies.get("marginpulse_session")
    customer_id = verify_dashboard_session(token) if token else None
    user = db.scalar(select(DashboardUser).where(DashboardUser.customer_id == customer_id)) if customer_id else None
    if not user or not verify_dashboard_session(token, user.session_version):
        raise HTTPException(status_code=401, detail="Dashboard session is no longer valid")
    return {"email": user.email, "customer_id": customer_id}


@app.post("/api/v1/auth/logout")
def dashboard_logout():
    result = JSONResponse({"logged_out": True})
    result.delete_cookie("marginpulse_session", path="/api/v1", httponly=True, secure=settings.cookie_secure, samesite="lax")
    return result


@app.get("/api/v1/auth/api-keys")
def list_api_keys(request: Request, db: Session = Depends(get_db)):
    user = require_dashboard_user(request, db)
    keys = db.scalars(select(APIKey).where(APIKey.customer_id == user.customer_id).order_by(APIKey.created_at.desc())).all()
    return {"items": [
        {"id": key.id, "name": key.name, "created_at": key.created_at, "revoked_at": key.revoked_at,
         "is_active": key.revoked_at is None}
        for key in keys
    ]}


@app.post("/api/v1/auth/api-keys")
def create_api_key(body: APIKeyCreateRequest, request: Request, db: Session = Depends(get_db)):
    user = require_dashboard_user(request, db)
    raw_key = f"mp_live_{secrets.token_urlsafe(32)}"
    key = APIKey(customer_id=user.customer_id, key_hash=hash_api_key(raw_key), name=body.name.strip())
    if not key.name:
        raise HTTPException(status_code=422, detail="API key name cannot be blank")
    db.add(key)
    db.commit()
    db.refresh(key)
    return {"id": key.id, "name": key.name, "api_key": raw_key, "created_at": key.created_at}


@app.delete("/api/v1/auth/api-keys/{key_id}")
def revoke_api_key(key_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_dashboard_user(request, db)
    key = db.scalar(select(APIKey).where(APIKey.id == key_id, APIKey.customer_id == user.customer_id))
    if not key:
        raise HTTPException(status_code=404, detail="API key not found")
    if key.revoked_at is None:
        key.revoked_at = datetime.now(timezone.utc)
        db.commit()
    return {"revoked": True, "id": key.id}


@app.post("/api/v1/auth/sessions/revoke")
def revoke_dashboard_sessions(request: Request, db: Session = Depends(get_db)):
    user = require_dashboard_user(request, db)
    user.session_version += 1
    db.commit()
    result = JSONResponse({"sessions_revoked": True})
    result.delete_cookie("marginpulse_session", path="/api/v1", httponly=True, secure=settings.cookie_secure, samesite="lax")
    return result


@app.post("/api/v1/analyze/customers")
async def analyze_customer_csv(
    request: Request,
    file: UploadFile = File(...),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    customer_id: str = Depends(authenticate),
    db: Session = Depends(get_db),
):
    key = require_idempotency(idempotency_key)
    if file.content_type not in ("text/csv", "application/vnd.ms-excel", "application/octet-stream"):
        raise HTTPException(status_code=415, detail="Upload a CSV file")
    content = await file.read(settings.max_upload_bytes + 1)
    if len(content) > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail=f"CSV exceeds {settings.max_upload_bytes // (1024 * 1024)} MB")
    request_hash = request_fingerprint("customer_analysis", content)
    previous = existing_usage(db, customer_id, key, "customer_analysis", request_hash)
    if previous:
        return {**decode_result(previous), "duplicate": True}
    try:
        rows, issues = parse_customer_csv(content, settings.max_csv_rows)
        result = analyze_customers(rows)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    analysis_id = str(uuid.uuid4())
    response = {"analysis_id": analysis_id, **result, "issues": issues}
    analysis = Analysis(id=analysis_id, customer_id=customer_id, result_json=json.dumps(response))
    db.add(analysis)
    try:
        event, created = record_usage(
            db, customer_id=customer_id, operation_id=analysis_id, operation_type="customer_analysis",
            quantity=len(result["customers"]), idempotency_key=key, request_hash=request_hash,
            result_json=json.dumps(response), analysis_id=analysis_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not created:
        db.rollback()
        return {**decode_result(event), "duplicate": True}
    db.commit()
    return {**response, "usage_event_id": event.id, "duplicate": False}


@app.get("/api/v1/analyses/{analysis_id}")
def get_analysis(analysis_id: str, customer_id: str = Depends(authenticate), db: Session = Depends(get_db)):
    analysis = db.scalar(select(Analysis).where(Analysis.id == analysis_id, Analysis.customer_id == customer_id))
    if not analysis:
        raise HTTPException(status_code=404, detail="Analysis not found")
    return json.loads(analysis.result_json)


@app.get("/api/v1/analyses/{analysis_id}/customers")
def get_analysis_customers(
    analysis_id: str,
    page: int = 1,
    page_size: int = 50,
    customer_id: str = Depends(authenticate),
    db: Session = Depends(get_db),
):
    if page < 1 or page_size < 1 or page_size > 100:
        raise HTTPException(status_code=422, detail="page must be positive and page_size must be between 1 and 100")
    analysis = db.scalar(select(Analysis).where(Analysis.id == analysis_id, Analysis.customer_id == customer_id))
    if not analysis:
        raise HTTPException(status_code=404, detail="Analysis not found")
    customers = json.loads(analysis.result_json)["customers"]
    start = (page - 1) * page_size
    return {"items": customers[start:start + page_size], "page": page, "page_size": page_size, "total": len(customers)}


@app.get("/api/v1/analyses/{analysis_id}/summary")
def get_analysis_summary(analysis_id: str, customer_id: str = Depends(authenticate), db: Session = Depends(get_db)):
    analysis = db.scalar(select(Analysis).where(Analysis.id == analysis_id, Analysis.customer_id == customer_id))
    if not analysis:
        raise HTTPException(status_code=404, detail="Analysis not found")
    return json.loads(analysis.result_json)["summary"]


@app.post("/api/v1/analyze/leakage")
def leakage_report(
    body: LeakageReportRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    customer_id: str = Depends(authenticate),
    db: Session = Depends(get_db),
):
    key = require_idempotency(idempotency_key)
    try:
        request_hash = request_fingerprint("leakage_report", body.model_dump(mode="json"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Invalid leakage report request") from exc
    previous = existing_usage(db, customer_id, key, "leakage_report", request_hash)
    if previous:
        return {"operation_id": previous.operation_id, "insights": decode_result(previous), "duplicate": True}
    analysis_id = body.analysis_id
    analysis = db.scalar(select(Analysis).where(Analysis.id == analysis_id, Analysis.customer_id == customer_id)) if analysis_id else None
    if not analysis:
        raise HTTPException(status_code=404, detail="Analysis not found")
    customers = json.loads(analysis.result_json)["customers"]
    operation_id = str(uuid.uuid4())
    insights = detect_margin_leakage(customers)
    try:
        event, created = record_usage(
            db, customer_id=customer_id, operation_id=operation_id, operation_type="leakage_report",
            quantity=1, idempotency_key=key, request_hash=request_hash, result_json=json.dumps(insights),
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not created:
        return {"operation_id": event.operation_id, "insights": decode_result(event), "duplicate": True}
    db.commit()
    return {"operation_id": operation_id, "insights": insights, "duplicate": False, "usage_event_id": event.id}


@app.post("/api/v1/analyze/pricing-simulation")
def pricing_simulation(
    body: PricingSimulationRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    customer_id: str = Depends(authenticate),
    db: Session = Depends(get_db),
):
    key = require_idempotency(idempotency_key)
    try:
        request_hash = request_fingerprint("pricing_simulation", body.model_dump(mode="json"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Invalid pricing simulation request") from exc
    previous = existing_usage(db, customer_id, key, "pricing_simulation", request_hash)
    if previous:
        return {"operation_id": previous.operation_id, "result": decode_result(previous), "duplicate": True}
    customers = body.customers
    if body.analysis_id:
        analysis = db.scalar(select(Analysis).where(Analysis.id == body.analysis_id, Analysis.customer_id == customer_id))
        if not analysis:
            raise HTTPException(status_code=404, detail="Analysis not found")
        customers = json.loads(analysis.result_json)["customers"]
    if not customers:
        raise HTTPException(status_code=422, detail="Provide customers or an analysis_id")
    try:
        result = simulate_pricing(customers, body.price_increase_pct)
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    operation_id = str(uuid.uuid4())
    try:
        event, created = record_usage(
            db, customer_id=customer_id, operation_id=operation_id, operation_type="pricing_simulation",
            quantity=1, idempotency_key=key, request_hash=request_hash, result_json=json.dumps(result),
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not created:
        return {"operation_id": event.operation_id, "result": decode_result(event), "duplicate": True}
    db.commit()
    return {"operation_id": operation_id, "result": result, "duplicate": False, "usage_event_id": event.id}


@app.get("/api/v1/usage")
def usage(customer_id: str = Depends(authenticate), db: Session = Depends(get_db)):
    events = db.scalars(select(UsageEvent).where(UsageEvent.customer_id == customer_id).order_by(UsageEvent.created_at.desc()).limit(100)).all()
    return {"items": [
        {"operation_id": event.operation_id, "operation_type": event.operation_type, "quantity": event.quantity,
         "unit_price": event.unit_price, "billing_status": event.billing_status, "created_at": event.created_at}
        for event in events
    ]}


@app.get("/api/v1/billing")
def billing_history(customer_id: str = Depends(authenticate), db: Session = Depends(get_db)):
    events = db.scalars(select(BillingEvent).where(BillingEvent.customer_id == customer_id).order_by(BillingEvent.created_at.desc()).limit(100)).all()
    usage_total = db.scalar(select(func.coalesce(func.sum(UsageEvent.quantity * UsageEvent.unit_price), 0)).where(UsageEvent.customer_id == customer_id))
    subscription = db.get(TenantBilling, customer_id)
    invoices = []
    for event in events:
        if event.event_type not in ("invoice.paid", "invoice.payment_succeeded", "invoice.payment_failed"):
            continue
        data = json.loads(event.data_json)
        invoices.append({
            "event_type": event.event_type,
            "status": event.status,
            "invoice_number": data.get("number"),
            "currency": data.get("currency", "usd").upper(),
            "amount_paid": data.get("amount_paid", 0) / 100,
            "amount_due": data.get("amount_due", 0) / 100,
            "hosted_invoice_url": data.get("hosted_invoice_url"),
            "invoice_pdf": data.get("invoice_pdf"),
            "created_at": event.created_at,
        })
    return {
        "subscription_events": [{"type": event.event_type, "status": event.status, "created_at": event.created_at} for event in events],
        "subscription": {
            "status": subscription.subscription_status if subscription else "not_started",
            "payment_status": subscription.payment_status if subscription else "unknown",
            "current_period_end": subscription.current_period_end if subscription else None,
        },
        "invoices": invoices,
        "usage_total": round(usage_total, 2),
        "stripe_configured": bool(settings.stripe_secret_key and settings.stripe_price_id and settings.stripe_webhook_secret),
    }


@app.post("/api/v1/billing/checkout")
def create_checkout_session(customer_id: str = Depends(authenticate)):
    if not settings.stripe_secret_key or not settings.stripe_price_id or not settings.stripe_webhook_secret:
        raise HTTPException(status_code=503, detail="Set STRIPE_SECRET_KEY, STRIPE_PRICE_ID, and STRIPE_WEBHOOK_SECRET to enable Checkout")
    try:
        import stripe
        stripe.api_key = settings.stripe_secret_key
        with checkout_customer_lock:
            with SessionLocal() as db:
                if db.get_bind().dialect.name == "postgresql":
                    db.execute(
                        text("SELECT pg_advisory_xact_lock(hashtextextended(:tenant_id, 0))"),
                        {"tenant_id": customer_id},
                    )
                linked = db.get(StripeCustomer, customer_id)
                if linked:
                    stripe_customer_id = linked.stripe_customer_id
                else:
                    stripe_customer = stripe.Customer.create(
                        metadata={"customer_id": customer_id},
                        idempotency_key=f"marginpulse-customer-{hashlib.sha256(customer_id.encode()).hexdigest()}",
                    )
                    stripe_customer_id = stripe_customer.id
                    db.add(StripeCustomer(customer_id=customer_id, stripe_customer_id=stripe_customer_id))
                    try:
                        db.commit()
                    except IntegrityError:
                        db.rollback()
                        linked = db.get(StripeCustomer, customer_id)
                        if not linked:
                            raise
                        stripe_customer_id = linked.stripe_customer_id
        session = stripe.checkout.Session.create(
            mode="subscription",
            line_items=[{"price": settings.stripe_price_id, "quantity": 1}],
            success_url=f"{settings.dashboard_origin.rstrip('/')}/dashboard?checkout=success",
            cancel_url=f"{settings.dashboard_origin.rstrip('/')}/dashboard?checkout=cancelled",
            customer=stripe_customer_id,
            metadata={"customer_id": customer_id},
        )
    except Exception as exc:
        logger.exception("Stripe Checkout session could not be created")
        raise HTTPException(status_code=502, detail="Unable to create Stripe Checkout session") from exc
    return {"checkout_url": session.url}


@app.post("/api/v1/billing/webhook")
async def stripe_webhook(request: Request, stripe_signature: str | None = Header(default=None, alias="Stripe-Signature"), db: Session = Depends(get_db)):
    if not settings.stripe_webhook_secret or not stripe_signature:
        raise HTTPException(status_code=400, detail="Stripe webhook signature configuration is required")
    try:
        import stripe
        event = stripe.Webhook.construct_event(await request.body(), stripe_signature, settings.stripe_webhook_secret)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid Stripe webhook signature or payload") from exc
    if db.scalar(select(BillingEvent).where(BillingEvent.stripe_event_id == event["id"])):
        return {"received": True, "duplicate": True}
    data = event.get("data", {}).get("object", {})
    customer = data.get("metadata", {}).get("customer_id")
    stripe_customer_id = data.get("customer")
    if not customer and stripe_customer_id:
        linked_customer = db.scalar(select(StripeCustomer).where(StripeCustomer.stripe_customer_id == stripe_customer_id))
        customer = linked_customer.customer_id if linked_customer else None
    event_type = event["type"]
    snapshot_fields = (
        "id", "status", "number", "currency", "amount_paid", "amount_due",
        "hosted_invoice_url", "invoice_pdf", "current_period_end", "period_end",
    )
    snapshot = {field: data[field] for field in snapshot_fields if field in data}
    db.add(BillingEvent(
        stripe_event_id=event["id"], event_type=event_type, customer_id=customer,
        status=str(data.get("status") or ("paid" if event_type in ("invoice.paid", "invoice.payment_succeeded") else "payment_failed" if event_type == "invoice.payment_failed" else "received")),
        data_json=json.dumps(snapshot),
    ))
    if customer:
        billing_state = db.get(TenantBilling, customer) or TenantBilling(customer_id=customer)
        if event_type.startswith("customer.subscription."):
            billing_state.stripe_subscription_id = data.get("id")
            billing_state.subscription_status = str(data.get("status") or ("canceled" if event_type == "customer.subscription.deleted" else "unknown"))
            period_end = data.get("current_period_end")
            billing_state.current_period_end = datetime.fromtimestamp(period_end, timezone.utc) if period_end else None
        elif event_type in ("invoice.paid", "invoice.payment_succeeded"):
            billing_state.payment_status = "paid"
        elif event_type == "invoice.payment_failed":
            billing_state.payment_status = "payment_failed"
            if billing_state.subscription_status == "active":
                billing_state.subscription_status = "past_due"
        if db.get(TenantBilling, customer) is None:
            db.add(billing_state)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if db.scalar(select(BillingEvent).where(BillingEvent.stripe_event_id == event["id"])):
            return {"received": True, "duplicate": True}
        raise
    return {"received": True, "duplicate": False}


@app.get("/api/v1/pricing")
def pricing():
    return {"prices": PRICES, "currency": "USD", "note": "Illustrative demonstration rates; configure validated prices before production use."}
