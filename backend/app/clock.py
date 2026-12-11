from datetime import datetime, timezone


def get_now() -> datetime:
    """FastAPI dependency for the current UTC time; tests override it."""
    return datetime.now(timezone.utc)
