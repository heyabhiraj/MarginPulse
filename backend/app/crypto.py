"""Fernet encryption of tenant secrets (Stripe keys) under MARGINPULSE_SECRET_KEY.

The Fernet is built from settings on every call, so a changed key takes effect at once. Error messages never carry the
plaintext, the token or the server key, and the underlying exception is not chained.
"""

from cryptography.fernet import Fernet, InvalidToken

from app.config import settings


class SecretKeyMissing(RuntimeError):
    """MARGINPULSE_SECRET_KEY is unset or is not a valid Fernet key."""


class SecretUnreadable(RuntimeError):
    """A stored secret can't be decrypted with the current MARGINPULSE_SECRET_KEY (rotated key or damaged token)."""


def _fernet() -> Fernet:
    key = settings.marginpulse_secret_key
    if not key:
        raise SecretKeyMissing("MARGINPULSE_SECRET_KEY is not set")
    try:
        return Fernet(key)
    except (ValueError, TypeError):
        raise SecretKeyMissing("MARGINPULSE_SECRET_KEY is not a valid Fernet key") from None


def encrypt_secret(plaintext: str) -> str:
    return _fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_secret(token: str) -> str:
    fernet = _fernet()
    try:
        return fernet.decrypt(token).decode("utf-8")
    except (InvalidToken, ValueError, TypeError):
        raise SecretUnreadable(
            "Stored secret can't be decrypted with the current MARGINPULSE_SECRET_KEY; reconnect Stripe") from None
