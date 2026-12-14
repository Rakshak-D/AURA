import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from backend.app.config import PLACEHOLDER_SECRETS, PROJECT_DIR, Settings


def test_configuration_defaults_are_deterministic(monkeypatch):
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("AURA_ENVIRONMENT", raising=False)
    settings = Settings(_env_file=None)

    assert settings.environment == "development"
    assert settings.host == "127.0.0.1"
    assert settings.port == 8000
    assert settings.agent_context_window == 8192
    assert settings.resolved_database_url.startswith("sqlite:///")


def test_configuration_environment_overrides(monkeypatch, tmp_path):
    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("PORT", "8123")
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AURA_CONTEXT_WINDOW", "16384")

    settings = Settings(_env_file=None)

    assert settings.environment == "test"
    assert settings.port == 8123
    assert settings.data_dir == (tmp_path / "data").resolve()
    assert settings.agent_context_window == 16384


def test_aura_environment_alias_is_supported(monkeypatch):
    monkeypatch.setenv("AURA_ENVIRONMENT", "test")
    assert Settings(_env_file=None).environment == "test"


@pytest.mark.parametrize("secret", [None, "short", "dev-only-change-me", "replace-this-local-development-secret-at-least-32-characters"])
def test_production_rejects_missing_or_insecure_auth_secret(monkeypatch, secret):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://aura.example.test")
    if secret is None:
        monkeypatch.delenv("AUTH_SECRET_KEY", raising=False)
    else:
        monkeypatch.setenv("AUTH_SECRET_KEY", secret)
    with pytest.raises(ValueError):
        Settings(_env_file=None)


def test_production_rejects_reload(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("AUTH_SECRET_KEY", "x" * 64)
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://aura.example.test")
    monkeypatch.setenv("RELOAD", "true")
    with pytest.raises(ValueError, match="RELOAD"):
        Settings(_env_file=None)


def test_production_can_read_auth_secret_from_file(monkeypatch, tmp_path):
    secret_file = tmp_path / "auth-secret"
    secret_file.write_text("file-secret-" + "x" * 64, encoding="utf-8")
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("AUTH_SECRET_KEY", "")
    monkeypatch.setenv("AUTH_SECRET_KEY_FILE", str(secret_file))
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://aura.example.test")
    settings = Settings(_env_file=None)
    assert settings.auth_secret_key == secret_file.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("ENVIRONMENT", "staging"),
        ("PORT", "0"),
        ("AURA_CONTEXT_WINDOW", "0"),
        ("AURA_MAX_OUTPUT_TOKENS", "9000"),
        ("AURA_MAX_STEPS", "0"),
        ("REMINDER_DELIVERY_TIMEOUT_SECONDS", "0"),
        ("WEBSOCKET_MAX_MESSAGE_BYTES", "0"),
        ("WEBSOCKET_HEARTBEAT_INTERVAL_SECONDS", "0"),
        ("WEBSOCKET_OUTBOUND_QUEUE_SIZE", "0"),
    ],
)
def test_invalid_configuration_is_rejected(monkeypatch, name, value):
    monkeypatch.setenv(name, value)

    with pytest.raises(ValueError):
        Settings(_env_file=None)


def test_development_replaces_the_published_signing_key(monkeypatch, tmp_path):
    for name in ("AUTH_SECRET_KEY", "AUTH_SECRET_KEY_FILE", "ENVIRONMENT", "AURA_ENVIRONMENT"):
        monkeypatch.delenv(name, raising=False)
    first = Settings(_env_file=None, DATA_DIR=tmp_path)
    first.init_dirs()
    again = Settings(_env_file=None, DATA_DIR=tmp_path)
    again.init_dirs()
    assert len(first.auth_secret_key) >= 32
    assert first.auth_secret_key not in PLACEHOLDER_SECRETS
    assert again.auth_secret_key == first.auth_secret_key


def test_startup_creates_a_complete_database_and_stops_cleanly():
    script = (
        "import asyncio\n"
        "from backend.app import main, database\n"
        "async def verify_lifespan():\n"
        "    async with main.lifespan(main.app):\n"
        "        assert database.schema_status()['ready']\n"
        "asyncio.run(verify_lifespan())\n"
    )
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as data_dir:
        environment = os.environ.copy()
        environment.update({"ENVIRONMENT": "test", "DATA_DIR": data_dir, "LOGS_DIR": data_dir})
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=PROJECT_DIR,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
    assert result.returncode == 0, result.stderr


def test_fastapi_application_is_constructed():
    from backend.app.main import app

    paths = set(app.openapi()["paths"])
    assert "/" in paths
    assert "/api/tasks" in paths
    assert "/api/chat/stream" in paths


def test_environment_files_are_not_tracked():
    tracked = subprocess.check_output(
        ["git", "ls-files", "--", ".env", ".env.example"],
        cwd=PROJECT_DIR,
        text=True,
    ).splitlines()

    assert ".env" not in tracked
    assert ".env.example" in tracked or Path(PROJECT_DIR, ".env.example").exists()


def test_a_second_start_notices_what_already_uses_the_port():
    import socket

    from backend.run_backend import who_answers

    with socket.create_server(("127.0.0.1", 0)) as busy:
        port = busy.getsockname()[1]
        busy.settimeout(0)
        assert who_answers("127.0.0.1", port) == "something else"
    assert who_answers("127.0.0.1", port) is None
