import pytest
from sqlalchemy.orm import sessionmaker

from app.models import MarginPolicy
from scripts import stripe_bootstrap

TEST_KEY = "sk_test_SECRETVALUE123"


@pytest.fixture()
def cli(monkeypatch, db_engine, fake_stripe):
    built = []
    monkeypatch.setattr(stripe_bootstrap.settings, "auto_migrate", False)
    monkeypatch.setattr(stripe_bootstrap.settings, "stripe_api_version", None)
    monkeypatch.setattr(stripe_bootstrap, "SessionLocal", sessionmaker(bind=db_engine, expire_on_commit=False))

    def gateway(key, version):
        built.append(key)
        return fake_stripe

    monkeypatch.setattr(stripe_bootstrap, "LiveStripeGateway", gateway)
    return built


def _mode(db_engine):
    with sessionmaker(bind=db_engine)() as s:
        return s.get(MarginPolicy, "aurva").enforcement_mode


def test_live_key_is_refused_before_any_gateway(monkeypatch, cli, capsys):
    monkeypatch.setattr(stripe_bootstrap.settings, "stripe_secret_key", "sk_live_SECRETVALUE123")
    assert stripe_bootstrap.main([]) != 0
    out = capsys.readouterr()
    assert cli == [] and "SECRETVALUE123" not in out.out + out.err


def test_missing_key_is_refused(monkeypatch, cli):
    monkeypatch.setattr(stripe_bootstrap.settings, "stripe_secret_key", None)
    assert stripe_bootstrap.main([]) != 0 and cli == []


def test_output_has_ids_but_never_the_key(monkeypatch, cli, capsys):
    monkeypatch.setattr(stripe_bootstrap.settings, "stripe_secret_key", TEST_KEY)
    assert stripe_bootstrap.main(["--seed-demo"]) == 0
    out = capsys.readouterr()
    assert "SECRETVALUE123" not in out.out + out.err and TEST_KEY not in out.out + out.err
    assert "meter:" in out.out and "cc_bluefin" in out.out and "clock:" in out.out
    assert cli == [TEST_KEY]


def test_mode_omitted_keeps_existing_mode(monkeypatch, cli, db_engine):
    monkeypatch.setattr(stripe_bootstrap.settings, "stripe_secret_key", TEST_KEY)
    assert stripe_bootstrap.main(["--mode", "enforce"]) == 0
    assert _mode(db_engine) == "enforce"
    assert stripe_bootstrap.main([]) == 0
    assert _mode(db_engine) == "enforce"
    assert stripe_bootstrap.main(["--mode", "shadow"]) == 0
    assert _mode(db_engine) == "shadow"
