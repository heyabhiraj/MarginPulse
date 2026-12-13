import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(__file__))

import pytest

from marginpulse import (MarginPulse, MarginPulseError, llm_usage_from_anthropic, llm_usage_from_gemini,
                         llm_usage_from_openai)


def make_server(script):
    """script(n, body, headers) -> (status, payload, extra_headers)"""
    state = {"requests": []}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            n = len(state["requests"])
            state["requests"].append({"path": self.path, "body": body, "key": self.headers.get("X-API-Key")})
            status, payload, extra = script(n, body)
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, state


def ok(body):
    return {"results": [{"call_id": c["call_id"], "status": "accepted", "billable_minutes": 1, "error": None} for c in body["calls"]]}


def rec(i):
    return {"call_id": f"c{i}", "customer": "x", "started_at": "2026-01-01T00:00:00Z", "duration_seconds": 60,
            "costs": {"stt": "0.01", "llm": "0.01", "tts": "0.01", "telephony": "0.01"}}


def test_chunks_and_retry():
    def script(n, body):
        if n == 0:
            return 503, {"error": {"message": "down"}}, {}
        return 200, ok(body), {}

    srv, state = make_server(script)
    sleeps = []
    mp = MarginPulse("k", base_url=f"http://127.0.0.1:{srv.server_port}/", sleep=sleeps.append)
    results = mp.record_calls([rec(i) for i in range(1001)])
    srv.shutdown()
    assert len(state["requests"]) == 4
    sizes = [len(r["body"]["calls"]) for r in state["requests"]]
    assert sizes == [500, 500, 500, 1]
    assert len(results) == 1001
    assert state["requests"][0]["path"] == "/api/v1/calls"
    assert state["requests"][0]["key"] == "k"
    assert sleeps == [0.5]


def test_chunk_sizes_without_retry():
    srv, state = make_server(lambda n, b: (200, ok(b), {}))
    mp = MarginPulse("k", base_url=f"http://127.0.0.1:{srv.server_port}", sleep=lambda s: None)
    assert len(mp.record_calls([rec(i) for i in range(1001)])) == 1001
    srv.shutdown()
    assert [len(r["body"]["calls"]) for r in state["requests"]] == [500, 500, 1]


def test_401_raises_without_key():
    srv, state = make_server(lambda n, b: (401, {"error": {"message": "Invalid API key"}}, {}))
    mp = MarginPulse("secret-key-123", base_url=f"http://127.0.0.1:{srv.server_port}", sleep=lambda s: None)
    with pytest.raises(MarginPulseError) as ei:
        mp.record_calls([rec(1)])
    srv.shutdown()
    assert ei.value.status == 401
    assert "Invalid API key" in str(ei.value)
    assert "secret-key-123" not in str(ei.value)
    assert len(state["requests"]) == 1


def test_empty_list_no_request():
    srv, state = make_server(lambda n, b: (200, ok(b), {}))
    mp = MarginPulse("k", base_url=f"http://127.0.0.1:{srv.server_port}")
    assert mp.record_calls([]) == []
    srv.shutdown()
    assert state["requests"] == []


def test_retry_after_honoured():
    def script(n, body):
        if n == 0:
            return 429, {"error": {"message": "slow"}}, {"Retry-After": "3"}
        return 200, ok(body), {}

    srv, state = make_server(script)
    sleeps = []
    mp = MarginPulse("k", base_url=f"http://127.0.0.1:{srv.server_port}", sleep=sleeps.append)
    mp.record_calls([rec(1)])
    srv.shutdown()
    assert sleeps == [3.0]


def test_gives_up_after_max_retries():
    srv, state = make_server(lambda n, b: (503, {}, {}))
    sleeps = []
    mp = MarginPulse("k", base_url=f"http://127.0.0.1:{srv.server_port}", sleep=sleeps.append)
    with pytest.raises(MarginPulseError) as ei:
        mp.record_calls([rec(1)])
    srv.shutdown()
    assert ei.value.status == 503
    assert len(state["requests"]) == 4
    assert sleeps == [0.5, 1, 2]


def test_read_timeout_retried():
    import time

    def script(n, body):
        if n == 0:
            time.sleep(0.6)
        return 200, ok(body), {}

    srv, state = make_server(script)
    sleeps = []
    mp = MarginPulse("k", base_url=f"http://127.0.0.1:{srv.server_port}", timeout=0.2, sleep=sleeps.append)
    assert len(mp.record_calls([rec(1)])) == 1
    srv.shutdown()
    assert sleeps == [0.5]
    assert len(state["requests"]) == 2


def test_garbled_200_body_raises_after_retries():
    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Length", "8")
            self.end_headers()
            self.wfile.write(b"not json")

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    sleeps = []
    mp = MarginPulse("secret-key-123", base_url=f"http://127.0.0.1:{srv.server_port}", sleep=sleeps.append)
    with pytest.raises(MarginPulseError) as ei:
        mp.record_calls([rec(1)])
    srv.shutdown()
    assert ei.value.status is None
    assert "secret-key-123" not in str(ei.value)
    assert sleeps == [0.5, 1, 2]


def test_api_key_with_trailing_newline_is_stripped():
    srv, state = make_server(lambda n, b: (200, ok(b), {}))
    mp = MarginPulse("abc123\n", base_url=f"http://127.0.0.1:{srv.server_port}")
    assert len(mp.record_calls([rec(1)])) == 1
    srv.shutdown()
    assert state["requests"][0]["key"] == "abc123"


def test_api_key_with_inner_newline_rejected_without_echo():
    with pytest.raises(ValueError) as ei:
        MarginPulse("abc\n123")
    assert "abc" not in str(ei.value)
    with pytest.raises(ValueError):
        MarginPulse("  ")


def test_network_error_message_never_contains_key(monkeypatch):
    import urllib.request

    def boom(*a, **k):
        raise OSError("connection to secret-key-123 failed")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    mp = MarginPulse("secret-key-123", sleep=lambda s: None)
    with pytest.raises(MarginPulseError) as ei:
        mp.record_calls([rec(1)])
    assert "secret-key-123" not in str(ei.value)
    assert ei.value.status is None


def usage_ev(i):
    return {"event_id": f"e{i}", "customer": "x", "occurred_at": "2026-01-01T00:00:00Z", "quantity": 1000,
            "costs": {"llm": "0.01"}}


def usage_ok(body):
    return {"results": [{"event_id": e["event_id"], "status": "accepted", "billable_units": 1000, "error": None}
                        for e in body["events"]]}


def test_record_usage_posts_events_in_chunks_of_500():
    srv, state = make_server(lambda n, b: (200, usage_ok(b), {}))
    mp = MarginPulse("k", base_url=f"http://127.0.0.1:{srv.server_port}", sleep=lambda s: None)
    results = mp.record_usage([usage_ev(i) for i in range(1001)])
    srv.shutdown()
    assert len(results) == 1001
    assert [r["path"] for r in state["requests"]] == ["/api/v1/usage"] * 3
    assert [len(r["body"]["events"]) for r in state["requests"]] == [500, 500, 1]
    assert state["requests"][0]["key"] == "k"
    assert mp.record_usage([]) == []


def test_record_usage_retries_on_503():
    srv, state = make_server(lambda n, b: (503, {}, {}) if n == 0 else (200, usage_ok(b), {}))
    sleeps = []
    mp = MarginPulse("secret-key-123", base_url=f"http://127.0.0.1:{srv.server_port}", sleep=sleeps.append)
    assert len(mp.record_usage([usage_ev(1)])) == 1
    srv.shutdown()
    assert sleeps == [0.5] and len(state["requests"]) == 2


def test_llm_usage_helpers_normalise_each_provider():
    from types import SimpleNamespace as NS
    openai = NS(model="gpt-x", usage=NS(prompt_tokens=1000, completion_tokens=50,
                                        prompt_tokens_details=NS(cached_tokens=400)))
    assert llm_usage_from_openai(openai) == {"provider": "openai", "model": "gpt-x", "input_tokens": 600,
                                            "output_tokens": 50, "cached_input_tokens": 400}
    claude = {"model": "claude-x", "usage": {"input_tokens": 100, "cache_creation_input_tokens": 20,
                                              "cache_read_input_tokens": 300, "output_tokens": 40}}
    assert llm_usage_from_anthropic(claude) == {"provider": "anthropic", "model": "claude-x", "input_tokens": 120,
                                               "output_tokens": 40, "cached_input_tokens": 300}
    gem = {"usageMetadata": {"promptTokenCount": 900, "cachedContentTokenCount": 100, "candidatesTokenCount": 30,
                             "thoughtsTokenCount": 20}}
    assert llm_usage_from_gemini(gem, "gemini-x") == {"provider": "gemini", "model": "gemini-x", "input_tokens": 800,
                                                      "output_tokens": 50, "cached_input_tokens": 100}
    assert llm_usage_from_openai(NS(model="m", usage=None))["input_tokens"] == 0
