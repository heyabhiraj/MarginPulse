from app.config import Settings, settings


def test_settings_ignores_compose_only_keys(tmp_path):
    env = tmp_path / "test.env"
    env.write_text("POSTGRES_PASSWORD=x\nMCP_API_KEY=y\nDEMO_CONSOLE=true\n")
    loaded = Settings(_env_file=env)
    assert loaded.demo_console is True


def test_tests_are_isolated_from_developer_env():
    assert not settings.stripe_secret_key
