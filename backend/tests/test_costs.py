import httpx
import pytest
from sqlalchemy import select

from app import provider_costs
from app.config import settings
from app.models import Call, RateCard
from app.ratecard import LlmUsage, price_micros

GPT = {"provider": "openai", "model": "gpt-test", "input_per_million_usd": "2.50", "output_per_million_usd": "10",
       "cached_input_per_million_usd": "1.25"}
CALL = {"call_id": "t1", "customer": "acme_c1", "occurred_at": "2026-12-19T10:00:00Z"}
EV = {"event_id": "e1", "customer": "acme_c1", "occurred_at": "2026-12-19T10:00:00Z", "quantity": 1000,
      "costs": {"embedding": "0.0001"},
      "llm_usage": {"provider": "openai", "model": "gpt-test", "input_tokens": 1000, "output_tokens": 500,
                    "cached_input_tokens": 2000}}


def test_price_micros_uses_rates_and_rounds():
    card = RateCard(tenant_id="t", provider="openai", model="m", input_micros_per_million=2_500_000,
                    output_micros_per_million=10_000_000, cached_input_micros_per_million=None)
    # 1000*2.5 + 500*10 + 2000*2.5 (cached falls back to input) = 12,500 micros per million tokens-scale
    assert price_micros(card, LlmUsage(provider="openai", model="m", input_tokens=1000, output_tokens=500,
                                       cached_input_tokens=2000)) == 12_500


def test_rate_card_crud_and_validation(api, growth):
    assert api.login("finance@acme.example").status_code == 200
    assert api.put("/api/v1/rates", json=GPT).status_code == 200
    rates = api.get("/api/v1/rates").json()["rates"]
    assert rates == [{"provider": "openai", "model": "gpt-test", "input_per_million_usd": "2.5",
                      "output_per_million_usd": "10", "cached_input_per_million_usd": "1.25"}]
    assert api.put("/api/v1/rates", json={**GPT, "input_per_million_usd": "abc"}).status_code == 422
    assert api.put("/api/v1/rates", json={**GPT, "provider": "Open AI"}).status_code == 422
    assert api.delete("/api/v1/rates/openai/gpt-test").status_code == 200
    assert api.get("/api/v1/rates").json()["rates"] == []


def test_ops_user_cannot_change_rates_but_can_read(api, growth, db):
    api.login("finance@acme.example")
    api.put("/api/v1/rates", json=GPT)
    assert api.get("/api/v1/rates").status_code == 200
    # an API key reads, and has no session role to write
    assert api.put("/api/v1/rates", json=GPT, headers={"X-API-Key": growth.api_key}).status_code in (401, 403)


def test_usage_event_priced_from_rate_card(api, growth, db):
    api.login("finance@acme.example")
    api.put("/api/v1/rates", json=GPT)
    r = api.post("/api/v1/usage", json={"events": [EV]}, headers={"X-API-Key": growth.api_key})
    assert r.json()["results"][0]["status"] == "accepted"
    row = db.scalar(select(Call).where(Call.call_id == "e1"))
    # 1000 x 2.5 + 500 x 10 + 2000 x 1.25 = 10,000 micros; plus embedding 100 micros
    assert row.costs_json == {"embedding": 100, "llm": 10_000} and row.cost_total_micros == 10_100
    assert '"llm_usage"' in row.attributes_json and '"gpt-test"' in row.attributes_json


def test_unknown_model_is_rejected_with_a_clear_message(api, growth):
    r = api.post("/api/v1/usage", json={"events": [EV]}, headers={"X-API-Key": growth.api_key})
    res = r.json()["results"][0]
    assert res["status"] == "rejected" and "no rate for openai/gpt-test" in res["error"]


def test_explicit_cost_wins_over_the_rate_card(api, growth, db):
    api.login("finance@acme.example")
    api.put("/api/v1/rates", json=GPT)
    ev = {**EV, "costs": {"llm": "0.5", "embedding": "0.0001"}}
    api.post("/api/v1/usage", json={"events": [ev]}, headers={"X-API-Key": growth.api_key})
    row = db.scalar(select(Call).where(Call.call_id == "e1"))
    assert row.costs_json["llm"] == 500_000


def _fake_get(payload_by_host):
    def fake(url, **kw):
        host = url.split("/")[2]
        status, body = payload_by_host[host]
        return httpx.Response(status, json=body, request=httpx.Request("GET", url))
    return fake


def test_fetchers_parse_openai_dollars_and_anthropic_cents(monkeypatch):
    from datetime import datetime, timezone
    a, b = datetime(2026, 12, 1, tzinfo=timezone.utc), datetime(2026, 12, 8, tzinfo=timezone.utc)
    monkeypatch.setattr(provider_costs.httpx, "get", _fake_get({
        "api.openai.com": (200, {"data": [{"results": [{"amount": {"value": 1.5, "currency": "usd"}},
                                                       {"amount": {"value": "0.25"}}]}], "has_more": False}),
        "api.anthropic.com": (200, {"data": [{"results": [{"amount": "123.45", "currency": "USD"}]}],
                                    "has_more": False})}))
    assert provider_costs.fetch_openai("k", a, b) == 1_750_000
    assert provider_costs.fetch_anthropic("k", a, b) == 1_234_500  # "123.45" cents = $1.2345


def test_fetch_errors_are_readable(monkeypatch):
    from datetime import datetime, timezone
    a = datetime(2026, 12, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(provider_costs.httpx, "get", _fake_get({"api.openai.com": (401, {})}))
    with pytest.raises(provider_costs.ProviderError, match="admin key"):
        provider_costs.fetch_openai("k", a, a)


def test_connect_and_drift(api, growth, db, monkeypatch):
    api.login("finance@acme.example")
    api.put("/api/v1/rates", json=GPT)
    api.post("/api/v1/usage", json={"events": [EV]}, headers={"X-API-Key": growth.api_key})  # reports $0.01 llm
    monkeypatch.setattr(provider_costs, "FETCHERS", {"openai": lambda key, s, e: 25_000, "anthropic": lambda key, s, e: 0})
    assert api.put("/api/v1/providers/openai", json={"admin_key": "sk-admin-123456"}).status_code == 200
    assert api.put("/api/v1/providers/gemini", json={"admin_key": "sk-admin-123456"}).status_code == 404
    assert {p["provider"]: p["connected"] for p in api.get("/api/v1/providers").json()["providers"]} == {
        "openai": True, "anthropic": False}
    [row] = api.get("/api/v1/providers/drift?days=90").json()["providers"]
    assert row["provider"] == "openai" and row["reported_micros"] == 10_000 and row["reported_calls"] == 1
    assert row["provider_micros"] == 25_000 and row["drift_micros"] == 15_000 and row["drift_pct"] == 60.0
    assert api.delete("/api/v1/providers/openai").status_code == 200


def test_bad_key_is_not_stored(api, growth, monkeypatch):
    api.login("finance@acme.example")

    def deny(key, s, e):
        raise provider_costs.ProviderError("The provider rejected this key. It must be an admin key.")

    monkeypatch.setattr(provider_costs, "FETCHERS", {"openai": deny, "anthropic": deny})
    r = api.put("/api/v1/providers/openai", json={"admin_key": "sk-admin-123456"})
    assert r.status_code == 400
    assert api.get("/api/v1/providers").json()["providers"][0]["connected"] is False
