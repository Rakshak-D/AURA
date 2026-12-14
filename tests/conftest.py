"""Shared deterministic fixtures for the AURA test suite."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import asyncio
import json
import re
import threading
import zlib
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from starlette.testclient import TestClient

from backend.app import database, main
from backend.app.auth import hash_password
from backend.app.config import config
from backend.app.providers.secret_store import MasterKeyMaterial, SecretStore
from backend.app.providers.service import ProviderService, get_provider_service
from backend.app.models.sql_models import Base, User
from backend.app.services import desktop, reminder_service
from backend.app.websocket_manager import manager


@event.listens_for(Engine, "connect")
def _skip_fsync(dbapi_connection, _record):
    """Throwaway databases need no crash safety, and waiting on the disk dominates the suite."""
    if type(dbapi_connection).__module__.startswith("sqlite3"):
        dbapi_connection.execute("PRAGMA synchronous=OFF")


class SyntheticProviderTransport:
    """Provider transport boundary with controlled local responses and no sockets."""

    def __init__(self) -> None:
        from types import SimpleNamespace

        self.requests: list[dict[str, object]] = []
        self.streams_opened = 0
        self.streams_closed = 0
        self.slow_stream_started = False
        self.next_stream_behavior: str | None = None
        # Queued assistant turns: text, or a list of (tool name, arguments).
        self.script: list[object] = []
        # Answer to the separate request that lists the parts of a message.
        self.checklist: dict[str, object] = {"items": []}
        self.loaded_models = ["qwen2.5:latest"]
        self.streams_closed_event = threading.Event()
        self.release_slow_stream = threading.Event()
        self.limits = SimpleNamespace(
            max_response_bytes=1_048_576,
            max_streamed_response_bytes=4_194_304,
        )

    @staticmethod
    def _message(body: bytes | str | None) -> tuple[str, str]:
        payload = json.loads(body or b"{}")
        messages = payload.get("messages", [])
        user_message = next(
            (item.get("content", "") for item in reversed(messages) if item.get("role") == "user"),
            "",
        )
        return str(payload.get("model", "")), str(user_message)

    @staticmethod
    def _status(message: str, url: str = "", headers=None, model_id: str = "") -> int:
        authorization = next(
            (str(value) for key, value in (headers or {}).items() if key.lower() == "authorization"),
            "",
        )
        if "SYNTHETIC_AUTH_FAILURE" in message or "SYNTHETIC_BROWSER_API_KEY" in authorization:
            return 401
        if "SYNTHETIC_MODEL_MISSING" in message or "SYNTHETIC_MODEL_MISSING" in model_id or "synthetic-model-missing" in url:
            return 404
        if "SYNTHETIC_UNAVAILABLE" in message or "synthetic-unavailable" in url:
            return 503
        return 200

    @staticmethod
    def _response(status_code: int, value: object):
        from types import SimpleNamespace

        return SimpleNamespace(
            status_code=status_code,
            headers=(("content-type", "application/json"),),
            body=json.dumps(value).encode("utf-8"),
        )

    def _record(self, method, url, context, headers, body) -> tuple[str, str]:
        from backend.app.providers.endpoint_policy import EndpointPolicy

        EndpointPolicy().preflight_local_only(context)
        self.requests.append(
            {"method": method, "url": url, "context": context, "headers": dict(headers or {}), "body": body}
        )
        return self._message(body)

    async def request(self, method, url, *, context, headers=None, body=None):
        model_id, message = self._record(method, url, context, headers, body)
        status = self._status(message, url, headers, model_id)
        path = url.split("?", 1)[0]
        if path.endswith("/api/tags"):
            value = {"models": [{"name": "qwen2.5:latest", "model": "qwen2.5:latest"}]}
        elif path.endswith("/api/show"):
            value = {"capabilities": ["tools", "embedding"], "model_info": {"x.context_length": 8192}}
        elif path.endswith("/api/ps"):
            value = {"models": [{"name": name, "model": name} for name in self.loaded_models]}
        elif path.endswith("/api/embed"):
            # Deterministic bag-of-words vectors: shared words mean similar vectors.
            text = str(json.loads(body)["input"]).lower()
            vector = [0.001] * 64
            for word in re.findall(r"[a-z]{3,}", text):
                vector[zlib.crc32(word.encode()) % 64] += 1.0
            value = {"model": model_id, "embeddings": [vector]}
        elif path.endswith("/v1/models"):
            value = {"data": [{"id": "gpt-test"}, {"id": "gpt-test-2"}]}
        elif path.endswith("/api/chat") and isinstance(json.loads(body).get("format"), dict):
            value = {
                "model": model_id, "done": True, "done_reason": "stop",
                "message": {"role": "assistant", "content": json.dumps(self.checklist)},
            }
        elif path.endswith("/api/chat"):
            value = {
                "model": model_id,
                "done": True,
                "done_reason": "stop",
                "message": {"role": "assistant", "content": "Synthetic provider response."},
            }
        elif path.endswith("/v1/chat/completions"):
            value = {
                "model": model_id,
                "choices": [{
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": "Synthetic provider response."},
                }],
            }
        else:
            value = {"error": {"message": "synthetic upstream failure"}}
        return self._response(status, value)

    def stream(self, method, url, *, context, headers=None, body=None):
        return SyntheticProviderStream(self, method, url, context, headers, body)


class SyntheticProviderStream:
    def __init__(self, transport, method, url, context, headers, body) -> None:
        self.transport = transport
        self.method = method
        self.url = url
        self.context = context
        self.headers_in = headers
        self.body = body
        self.status_code = 200
        self.headers = (("content-type", "application/x-ndjson"),)
        self.frames: list[bytes] = []
        self.after_gate_frames: list[bytes] = []
        self.behavior: str | None = None

    async def __aenter__(self):
        from backend.app.providers.endpoint_policy import EndpointPolicy

        EndpointPolicy().preflight_local_only(self.context)
        model_id, message = self.transport._message(self.body)
        self.behavior = self.transport.next_stream_behavior or next(
            (
                behavior
                for marker, behavior in (
                    ("SYNTHETIC_STREAM_INTERRUPTED", "interrupted"),
                    ("SYNTHETIC_PROGRESSIVE_STREAM", "progressive"),
                    ("SYNTHETIC_NAVIGATION_STREAM", "navigation"),
                    ("SYNTHETIC_SLOW_STREAM", "slow"),
                )
                if marker in message
            ),
            None,
        )
        self.transport.next_stream_behavior = None
        self.transport.requests.append({
            "method": self.method,
            "url": self.url,
            "context": self.context,
            "headers": dict(self.headers_in or {}),
            "body": self.body,
        })
        self.status_code = self.transport._status(message, self.url, self.headers_in, model_id)
        self.transport.streams_opened += 1
        self.transport.streams_closed_event.clear()
        self.transport.release_slow_stream.clear()
        if self.url.split("?", 1)[0].endswith("/api/chat"):
            if self.transport.script and self.behavior is None:
                turn = self.transport.script.pop(0)
                said = {"role": "assistant", "content": turn if isinstance(turn, str) else ""}
                if not isinstance(turn, str):
                    said["tool_calls"] = [{"function": {"name": name, "arguments": args}} for name, args in turn]
                self.frames = [
                    json.dumps({"model": model_id, "message": said, "done": False}).encode() + b"\n",
                    json.dumps({"model": model_id, "message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop"}).encode() + b"\n",
                ]
            elif self.behavior == "interrupted":
                self.frames = [json.dumps({"model": model_id, "message": {"role": "assistant", "content": "partial"}, "done": False}).encode() + b"\n"]
            elif self.behavior == "progressive":
                self.frames = [json.dumps({"model": model_id, "message": {"role": "assistant", "content": "Synthetic "}, "done": False}).encode() + b"\n"]
                self.after_gate_frames = [
                    json.dumps({"model": model_id, "message": {"role": "assistant", "content": "stream response."}, "done": False}).encode() + b"\n",
                    json.dumps({"model": model_id, "message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop"}).encode() + b"\n",
                ]
            elif self.behavior == "slow":
                self.frames = [json.dumps({"model": model_id, "message": {"role": "assistant", "content": "Synthetic partial"}, "done": False}).encode() + b"\n"]
            elif self.behavior == "navigation":
                self.frames = [json.dumps({"model": model_id, "message": {"role": "assistant", "content": "Synthetic partial"}, "done": False}).encode() + b"\n"]
                self.after_gate_frames = [
                    json.dumps({"model": model_id, "message": {"role": "assistant", "content": " late token"}, "done": False}).encode() + b"\n",
                    json.dumps({"model": model_id, "message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop"}).encode() + b"\n",
                ]
            else:
                self.frames = [
                    json.dumps({"model": model_id, "message": {"role": "assistant", "content": "Synthetic "}, "done": False}).encode() + b"\n",
                    json.dumps({"model": model_id, "message": {"role": "assistant", "content": "stream response."}, "done": False}).encode() + b"\n",
                    json.dumps({"model": model_id, "message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop"}).encode() + b"\n",
                ]
        elif self.behavior == "progressive":
            self.headers = (("content-type", "text/event-stream"),)
            self.frames = [
                f"data: {json.dumps({'model': model_id, 'choices': [{'index': 0, 'delta': {'content': 'Synthetic '}, 'finish_reason': None}]})}\n\n".encode()
            ]
            self.after_gate_frames = [
                f"data: {json.dumps({'model': model_id, 'choices': [{'index': 0, 'delta': {'content': 'stream response.'}, 'finish_reason': None}]})}\n\n".encode(),
                f"data: {json.dumps({'model': model_id, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]})}\n\n".encode(),
                b"data: [DONE]\n\n",
            ]
        elif self.behavior == "slow":
            self.headers = (("content-type", "text/event-stream"),)
            self.frames = [
                f"data: {json.dumps({'model': model_id, 'choices': [{'index': 0, 'delta': {'content': 'Synthetic partial'}, 'finish_reason': None}]})}\n\n".encode()
            ]
        else:
            self.headers = (("content-type", "text/event-stream"),)
            frames = [
                {"model": model_id, "choices": [{"index": 0, "delta": {"content": "Synthetic "}, "finish_reason": None}]},
                {"model": model_id, "choices": [{"index": 0, "delta": {"content": "stream response."}, "finish_reason": None}]},
                {"model": model_id, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            ]
            self.frames = [f"data: {json.dumps(frame)}\n\n".encode() for frame in frames] + [b"data: [DONE]\n\n"]
        self.model_id = model_id
        self.message = message
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        self.transport.streams_closed += 1
        self.transport.release_slow_stream.set()
        if self.transport.streams_closed == self.transport.streams_opened:
            self.transport.streams_closed_event.set()

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.frames:
            return self.frames.pop(0)
        if self.behavior in {"progressive", "navigation"}:
            self.transport.slow_stream_started = True
            await asyncio.to_thread(self.transport.release_slow_stream.wait)
            self.frames.extend(self.after_gate_frames)
            self.after_gate_frames.clear()
            if self.frames:
                return self.frames.pop(0)
        if self.behavior == "slow":
            self.transport.slow_stream_started = True
            await asyncio.to_thread(self.transport.release_slow_stream.wait)
        raise StopAsyncIteration


@pytest.fixture
def synthetic_provider_transport() -> SyntheticProviderTransport:
    return SyntheticProviderTransport()


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Apply stable markers without requiring every legacy test to be edited."""
    marker_by_name = {
        "test_authentication.py": ("api", "security"),
        "test_web_security.py": ("api", "security", "websocket"),
        "test_reminder_reliability.py": ("integration", "websocket"),
        "test_agent.py": ("ai", "security"),
        "test_database_integrity.py": ("integration",),
        "test_frontend_contracts.py": ("unit", "security"),
        "test_foundation.py": ("unit",),
    }
    for item in items:
        for marker in marker_by_name.get(item.path.name, ()):
            item.add_marker(getattr(pytest.mark, marker))


@pytest.fixture(autouse=True)
def isolated_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[sessionmaker[Session]]:
    """Install a fresh database and non-production runtime for every test."""
    runtime = tmp_path / "runtime"
    data_dir = runtime / "data"
    uploads_dir = data_dir / "uploads"
    logs_dir = data_dir / "logs"
    for directory in (data_dir, uploads_dir, logs_dir):
        directory.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        f"sqlite:///{(data_dir / 'test.db').as_posix()}",
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _enable_foreign_keys(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    # Patch every module-level database boundary, including imports that were
    # captured before this fixture ran. This is the important distinction from
    # only replacing database.SessionLocal.
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", factory)
    monkeypatch.setattr(main, "SessionLocal", factory)
    monkeypatch.setattr(
        reminder_service,
        "session_scope",
        lambda session_factory=None: database.session_scope(session_factory or factory),
    )
    monkeypatch.setattr(main, "init_db", lambda: None)
    # Tests never raise real notifications on the developer's desktop.
    monkeypatch.setattr(desktop, "available", lambda: False)
    monkeypatch.setattr(config, "environment", "test")
    monkeypatch.setattr(config, "data_dir", data_dir)
    monkeypatch.setattr(config, "db_path", data_dir / "test.db")
    monkeypatch.setattr(config, "uploads_dir", uploads_dir)
    monkeypatch.setattr(config, "logs_dir", logs_dir)
    monkeypatch.setattr(config, "reminder_scheduler_enabled", False)
    monkeypatch.setattr(config, "registration", "open")
    monkeypatch.setattr(config, "allowed_hosts", "testserver")
    monkeypatch.setattr(config, "auth_secret_key", "test-secret-key-with-at-least-32-bytes")
    from backend.app.utils.security import limiter

    if hasattr(limiter, "_storage"):
        limiter._storage.reset()

    yield factory
    # TestClient and explicit WebSocket fixtures normally perform orderly
    # shutdown. Clear residual bookkeeping as a final isolation guard so a
    # failed test cannot affect the next test's user/channel assertions.
    manager.active_connections.clear()
    manager.connection_users.clear()
    manager._states.clear()
    manager.loop = None
    if reminder_service.scheduler is not None:
        reminder_service.stop_scheduler()
    reminder_service.scheduler = None
    reminder_service.last_scheduler_tick = None
    engine.dispose()


@pytest.fixture
def api_client() -> Iterator[TestClient]:
    """A TestClient using the isolated runtime fixture above."""
    with TestClient(main.app) as client:
        yield client


@pytest.fixture
def auth_client(isolated_runtime) -> Iterator[tuple[TestClient, sessionmaker[Session]]]:
    """Backward-compatible authenticated client backed by the shared DB."""
    with TestClient(main.app) as client:
        yield client, isolated_runtime


@pytest.fixture
def user_factory() -> Callable[[Session, str], User]:
    """Create authenticated test users without sharing identities between tests."""

    def _create(db: Session, identifier: str = "user@example.com") -> User:
        user = User(
            username=identifier,
            email=identifier,
            password_hash=hash_password("test-password-123"),
            is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user

    return _create


class MemoryProtector:
    key = b"K" * 32

    def active_key(self):
        return MasterKeyMaterial("chat-test-key", self.key)

    def load_key(self, key_id):
        return self.key if key_id == "chat-test-key" else None

    def create_key(self):
        return MasterKeyMaterial("chat-test-key", self.key)


@pytest.fixture
def chat_api(auth_client, synthetic_provider_transport):
    client, factory = auth_client
    identifier = "streaming-chat@example.test"
    assert client.post(
        "/api/auth/register",
        json={"identifier": identifier, "password": "synthetic-password-123"},
    ).status_code == 201
    login = client.post(
        "/api/auth/login",
        json={"identifier": identifier, "password": "synthetic-password-123"},
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    service = ProviderService(
        transport=synthetic_provider_transport,
        secret_store=SecretStore(MemoryProtector()),
    )
    main.app.dependency_overrides[get_provider_service] = lambda: service
    yield client, headers, factory, service
    main.app.dependency_overrides.pop(get_provider_service, None)
