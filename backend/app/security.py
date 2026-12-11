import base64
import hashlib
import hmac
import json
import secrets
import time

from app.config import settings

SESSION_MAX_AGE = 8 * 60 * 60


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=64)
    return f"{base64.urlsafe_b64encode(salt).decode()}:{base64.urlsafe_b64encode(digest).decode()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        encoded_salt, encoded_digest = stored_hash.split(":", maxsplit=1)
        salt = base64.urlsafe_b64decode(encoded_salt)
        expected = base64.urlsafe_b64decode(encoded_digest)
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=len(expected))
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def create_dashboard_session(customer_id: str, session_version: int = 0, user_id: int | None = None) -> str:
    claims = {
        "customer_id": customer_id,
        "session_version": session_version,
        "expires_at": int(time.time()) + SESSION_MAX_AGE,
    }
    if user_id is not None:
        claims["user_id"] = user_id
    payload = json.dumps(claims, separators=(",", ":"))
    encoded = base64.urlsafe_b64encode(payload.encode("utf-8")).rstrip(b"=").decode("ascii")
    signature = hmac.new(settings.session_secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{encoded}.{signature}"


def verify_dashboard_session(token: str, session_version: int | None = None) -> str | None:
    try:
        encoded, provided_signature = token.split(".", maxsplit=1)
        expected_signature = hmac.new(settings.session_secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(provided_signature, expected_signature):
            return None
        payload = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        session = json.loads(payload)
        if int(session["expires_at"]) <= int(time.time()):
            return None
        if session_version is not None and int(session.get("session_version", 0)) != session_version:
            return None
        return str(session["customer_id"])
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None


def session_user_id(token: str) -> int | None:
    """User id carried by a verified, unexpired session token; None for legacy or invalid tokens."""
    try:
        encoded, provided_signature = token.split(".", maxsplit=1)
        expected_signature = hmac.new(settings.session_secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(provided_signature, expected_signature):
            return None
        session = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        if int(session["expires_at"]) <= int(time.time()):
            return None
        return int(session["user_id"]) if "user_id" in session else None
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None
