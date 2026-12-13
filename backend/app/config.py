import base64
import hashlib
import math
import os
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _env_file() -> str | Path | None:
    # MARGINPULSE_ENV_FILE overrides the env file path; empty string means no env file.
    override = os.environ.get("MARGINPULSE_ENV_FILE")
    if override is not None:
        return override or None
    return Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    app_env: Literal["development", "production"] = "development"
    auto_migrate: bool = True
    database_url: str = "sqlite:///./marginpulse.db"
    demo_api_key: str = Field(default="mp_demo_key_change_me", min_length=12)
    demo_customer_id: str = "demo"
    demo_company_name: str = "Aurva Voice"
    # Fernet key that encrypts stored Stripe keys; rotating it invalidates them (companies must reconnect).
    marginpulse_secret_key: str | None = Field(default=None, repr=False)
    stripe_secret_key: str | None = None
    stripe_webhook_secret: str | None = None
    stripe_price_id: str | None = None
    stripe_api_version: str | None = None
    voice_meter_event_name: str = "voice_minutes"
    demo_console: bool = False
    # "Explain this margin" (Gemini). Off unless a key is set; only aggregate numbers are sent, never customer names.
    gemini_api_key: str | None = Field(default=None, repr=False)
    gemini_model: str = "gemini-2.5-flash"
    embedded_worker: bool = False  # run the worker loop inside the API process (one-host deployments)
    feature_quotes: bool = True  # env FEATURE_QUOTES; off → quote routes answer 404, no quote fields or links
    feature_usage_alerts: bool = True  # env FEATURE_USAGE_ALERTS; off → alert routes answer 404, no banners
    feature_cancel_at_source: bool = True  # env FEATURE_CANCEL_AT_SOURCE; off → its routes answer 404
    rate_limit_per_minute: int = Field(default=600, gt=0)
    login_rate_limit_per_minute: int = Field(default=10, gt=0)
    worker_interval_seconds: float = Field(default=2.0, gt=0)
    verification_recheck_seconds: int = Field(default=30, gt=0)
    verification_max_wait_seconds: int = Field(default=3000, gt=0)
    event_pull_seconds: int = Field(default=5, gt=0)  # how often the worker pulls each self-serve tenant's events
    # A pulled event that keeps failing with a permanent error is skipped (recorded + audited) once it has failed at
    # least this many times over at least this many seconds; transient Stripe and database errors are never skipped.
    event_skip_after_attempts: int = Field(default=5, gt=0)
    event_skip_after_seconds: int = Field(default=120, gt=0)
    demo_sales_email: str = "sales@aurva.example"
    demo_sales_password: str = Field(default="mp_demo_password_change_me", min_length=12)
    stripe_meter_event_name: str = "marginpulse_usage"
    session_secret: str = Field(default="replace-this-demo-session-secret", min_length=32)
    demo_email: str = "owner@example.com"
    demo_password: str = Field(default="mp_demo_password_change_me", min_length=12)
    dashboard_origin: str = "http://localhost:3000"
    cookie_secure: bool = False
    max_upload_bytes: int = Field(default=5 * 1024 * 1024, gt=0)
    max_csv_rows: int = Field(default=10_000, gt=0)
    customer_analysis_unit_price: float = Field(default=0.05, gt=0, le=1_000_000, allow_inf_nan=False)
    pricing_simulation_price: float = Field(default=0.25, gt=0, le=1_000_000, allow_inf_nan=False)
    leakage_report_price: float = Field(default=1.0, gt=0, le=1_000_000, allow_inf_nan=False)
    model_config = SettingsConfigDict(
        env_file=_env_file(),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator("customer_analysis_unit_price", "pricing_simulation_price", "leakage_report_price")
    @classmethod
    def validate_currency_precision(cls, value: float) -> float:
        if not math.isclose(value * 100, round(value * 100), rel_tol=0, abs_tol=1e-8):
            raise ValueError("Billable rates must use whole cents")
        return value

    @field_validator("dashboard_origin")
    @classmethod
    def normalize_origin(cls, value: str) -> str:
        """Tolerate a bare host or trailing slash (Stripe rejects return URLs without a scheme)."""
        value = value.strip().rstrip("/")
        if value and not value.startswith(("http://", "https://")):
            local = value.startswith(("localhost", "127.0.0.1"))
            value = ("http://" if local else "https://") + value
        return value

    @field_validator("database_url")
    @classmethod
    def use_psycopg_driver(cls, value: str) -> str:
        """Hosted Postgres (Neon, Render) hands out postgres:// or postgresql:// URLs; SQLAlchemy needs the driver."""
        for prefix in ("postgres://", "postgresql://"):
            if value.startswith(prefix):
                return "postgresql+psycopg://" + value[len(prefix):]
        return value

    @model_validator(mode="after")
    def derive_dev_secret_key(self):
        """Development only: without MARGINPULSE_SECRET_KEY, derive the Fernet key from SESSION_SECRET so connecting a
        Stripe key works on a hosted demo with no extra setup. Production still requires the real key (below)."""
        if self.app_env == "development" and not self.marginpulse_secret_key:
            digest = hashlib.sha256(f"marginpulse-dev-fernet:{self.session_secret}".encode()).digest()
            self.marginpulse_secret_key = base64.urlsafe_b64encode(digest).decode()
        return self

    @model_validator(mode="after")
    def require_production_secrets(self):
        if self.app_env == "production":
            unsafe = (
                self.demo_api_key == "mp_demo_key_change_me"
                or self.demo_password == "mp_demo_password_change_me"
                or self.session_secret == "replace-this-demo-session-secret"
            )
            if unsafe:
                raise ValueError("Production requires non-default API key, dashboard password, and session secret")
            if not self.cookie_secure or not self.dashboard_origin.startswith("https://"):
                raise ValueError("Production requires COOKIE_SECURE=true and an HTTPS DASHBOARD_ORIGIN")
            if not self.database_url.startswith(("postgresql://", "postgresql+")) or "local-dev-only" in self.database_url:
                raise ValueError("Production requires PostgreSQL with a non-default database password")
            if self.auto_migrate:
                raise ValueError("Production requires AUTO_MIGRATE=false; run migrations as a deployment step")
            if not self.marginpulse_secret_key:
                raise ValueError("Production requires MARGINPULSE_SECRET_KEY to encrypt stored Stripe keys")
        return self


settings = Settings()
