"""MarginPulse Python SDK: zero dependencies, copy this file into your project.

    from marginpulse import MarginPulse
    mp = MarginPulse("mp_live_...", base_url="https://api.example.com")
    results = mp.record_calls([{...}])

Ingestion is idempotent by ``call_id``, so retries are always safe.
"""
from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.request
from typing import Callable, List, Optional

__all__ = ["MarginPulse", "MarginPulseError", "llm_usage_from_openai", "llm_usage_from_anthropic",
           "llm_usage_from_gemini"]

BATCH_SIZE = 500
_BACKOFF = (0.5, 1, 2)
_KEY_MSG = "api_key must be a non-empty string without whitespace"


class MarginPulseError(Exception):
    def __init__(self, status: Optional[int], message: str):
        super().__init__(f"MarginPulse API error ({status}): {message}")
        self.status = status
        self.message = message


class MarginPulse:
    def __init__(
        self,
        api_key: str,
        base_url: str = "http://localhost:8000",
        timeout: float = 10.0,
        max_retries: int = 3,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if not isinstance(api_key, str):
            raise ValueError(_KEY_MSG)
        api_key = api_key.strip()
        if not api_key or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in api_key):
            raise ValueError(_KEY_MSG)
        self._api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self._sleep = sleep

    def __repr__(self) -> str:
        return f"MarginPulse(base_url={self.base_url!r})"

    def record_calls(self, calls: List[dict]) -> List[dict]:
        results: List[dict] = []
        for i in range(0, len(calls), BATCH_SIZE):
            results.extend(self._post_chunk("/api/v1/calls", "calls", calls[i : i + BATCH_SIZE]))
        return results

    def record_usage(self, events: List[dict]) -> List[dict]:
        """Record usage events (tokens, requests, minutes or your own unit) with their per-event costs."""
        results: List[dict] = []
        for i in range(0, len(events), BATCH_SIZE):
            results.extend(self._post_chunk("/api/v1/usage", "events", events[i : i + BATCH_SIZE]))
        return results

    def _post_chunk(self, path: str, field: str, chunk: List[dict]) -> List[dict]:
        data = json.dumps({field: chunk}).encode("utf-8")
        attempt = 0
        while True:
            retry_after = None
            try:
                req = urllib.request.Request(
                    f"{self.base_url}{path}",
                    data=data,
                    method="POST",
                    headers={"Content-Type": "application/json", "X-API-Key": self._api_key},
                )
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8")).get("results", [])
            except urllib.error.HTTPError as exc:
                status = exc.code
                message = _error_message(exc)
                if status == 429 or status >= 500:
                    if status == 429:
                        retry_after = _parse_retry_after(exc.headers.get("Retry-After"))
                    error = MarginPulseError(status, message)
                else:
                    raise MarginPulseError(status, message) from None
            except (OSError, http.client.HTTPException, json.JSONDecodeError) as exc:
                error = MarginPulseError(None, f"network error: {type(exc).__name__}")
            if attempt >= self.max_retries:
                raise error
            delay = retry_after if retry_after is not None else _BACKOFF[min(attempt, len(_BACKOFF) - 1)]
            attempt += 1
            self._sleep(delay)


def _parse_retry_after(value: Optional[str]) -> Optional[float]:
    try:
        return max(0.0, float(value)) if value is not None else None
    except ValueError:
        return None


def _error_message(exc: urllib.error.HTTPError) -> str:
    try:
        body = json.loads(exc.read().decode("utf-8"))
        message = body["error"]["message"]
        if isinstance(message, str) and message:
            return message
    except Exception:
        pass
    return exc.reason or "request failed"


# --- token usage from a model response -------------------------------------------------------------------
# Put the result in a record as ``"llm_usage": ...`` and leave out ``costs["llm"]``: MarginPulse prices it from your
# rate card (Settings > Costs). ``input_tokens`` is the non-cached input; cached input is counted separately.

def _field(obj, name, default=0):
    """obj.name for an SDK response object, obj[name] for a dict; ``default`` when missing or None."""
    value = obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)
    return default if value is None else value


def llm_usage_from_openai(response, provider: str = "openai") -> dict:
    """From a chat completion or responses result (``response.usage``)."""
    usage = _field(response, "usage", None) or {}
    prompt = _field(usage, "prompt_tokens", None)
    if prompt is None:
        prompt = _field(usage, "input_tokens")
    out = _field(usage, "completion_tokens", None)
    if out is None:
        out = _field(usage, "output_tokens")
    details = _field(usage, "prompt_tokens_details", None) or _field(usage, "input_tokens_details", None) or {}
    cached = _field(details, "cached_tokens")
    return {"provider": provider, "model": _field(response, "model", ""), "input_tokens": max(prompt - cached, 0),
            "output_tokens": out, "cached_input_tokens": cached}


def llm_usage_from_anthropic(response, provider: str = "anthropic") -> dict:
    """From a Messages result. Cache writes are counted as ordinary input (their surcharge is not modelled)."""
    usage = _field(response, "usage", None) or {}
    return {"provider": provider, "model": _field(response, "model", ""),
            "input_tokens": _field(usage, "input_tokens") + _field(usage, "cache_creation_input_tokens"),
            "output_tokens": _field(usage, "output_tokens"),
            "cached_input_tokens": _field(usage, "cache_read_input_tokens")}


def llm_usage_from_gemini(response, model: str, provider: str = "gemini") -> dict:
    """From a generateContent result (``usage_metadata``/``usageMetadata``); thinking tokens bill as output."""
    meta = _field(response, "usage_metadata", None) or _field(response, "usageMetadata", None) or {}

    def pick(snake, camel):
        value = _field(meta, snake, None)
        return _field(meta, camel) if value is None else value

    prompt = pick("prompt_token_count", "promptTokenCount")
    cached = pick("cached_content_token_count", "cachedContentTokenCount")
    out = pick("candidates_token_count", "candidatesTokenCount") + pick("thoughts_token_count", "thoughtsTokenCount")
    return {"provider": provider, "model": model, "input_tokens": max(prompt - cached, 0), "output_tokens": out,
            "cached_input_tokens": cached}
