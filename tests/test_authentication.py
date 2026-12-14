from datetime import datetime, timedelta, timezone

import jwt
import pytest
from backend.app import exposure, main
from backend.app.config import config
from backend.app.models.sql_models import Reminder, Task, User
from scripts import reset_password
from starlette.testclient import TestClient


def register(client, identifier):
    return client.post(
        "/api/auth/register",
        json={"identifier": identifier, "password": "correct horse battery"},
    )


def login(client, identifier):
    response = client.post(
        "/api/auth/login",
        json={"identifier": identifier, "password": "correct horse battery"},
    )
    return response, {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_registration_login_me_and_hash(auth_client):
    client, factory = auth_client
    response = register(client, "alice@example.com")
    assert response.status_code == 201
    assert "password_hash" not in response.json()
    with factory() as db:
        user = db.query(User).one()
        assert user.password_hash and user.password_hash != "correct horse battery"

    login_response, headers = login(client, "alice@example.com")
    assert login_response.status_code == 200
    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["identifier"] == "alice@example.com"


def test_duplicate_and_invalid_login_are_rejected(auth_client):
    client, _ = auth_client
    assert register(client, "alice@example.com").status_code == 201
    assert register(client, "alice@example.com").status_code == 409
    assert (
        client.post(
            "/api/auth/login",
            json={"identifier": "alice@example.com", "password": "wrong password"},
        ).status_code
        == 401
    )


def _state(client):
    return client.get("/api/auth/registration").json()


def _attempt(client, identifier, code=None):
    body = {"identifier": identifier, "password": "correct horse battery", "setup_code": code}
    return client.post("/api/auth/register", json=body)


def test_aura_belongs_to_its_first_account(auth_client, monkeypatch):
    client, factory = auth_client
    monkeypatch.setattr(config, "registration", "first")
    with factory() as db:
        owner = User(name="User")  # what a version without accounts left behind
        db.add(owner)
        db.flush()
        db.add(Task(title="From before accounts", user_id=owner.id))
        db.commit()
    # The test client is not this computer, so it stands for another device on the network.
    assert _state(client) == {"open": True, "first": True, "needs_code": True}
    assert _attempt(client, "intruder").status_code == 403
    assert _attempt(client, "intruder", "AAAA-BBBB-CCCC").status_code == 403
    assert _attempt(client, "owner", exposure._setup_code.lower().replace("-", " ")).status_code == 201
    _, headers = login(client, "owner")
    assert [task["title"] for task in client.get("/api/tasks", headers=headers).json()] == ["From before accounts"]
    assert _state(client) == {"open": False, "first": False, "needs_code": False}
    refused = _attempt(client, "second", exposure._setup_code)
    assert refused.status_code == 403 and "turned off" in refused.json()["detail"]
    with factory() as db:
        assert db.query(User).count() == 1


def test_this_computer_needs_no_code_and_registration_can_be_closed(auth_client, monkeypatch):
    client, _ = auth_client
    monkeypatch.setattr(config, "registration", "closed")
    assert _attempt(client, "anyone").status_code == 403
    monkeypatch.setattr(config, "registration", "first")
    with TestClient(main.app, client=("127.0.0.1", 5000)) as here:
        assert _state(here)["needs_code"] is False
        assert _attempt(here, "owner").status_code == 201


@pytest.mark.parametrize(("host", "served"), [
    ("127.0.0.1:8000", True), ("localhost:8000", True), ("[::1]:8000", True), ("192.168.1.20:8000", True),
    ("evil.example", False), ("127.0.0.1.evil.example", False), ("", False),
])
def test_unknown_names_are_not_answered(auth_client, host, served):
    client, _ = auth_client
    assert (client.get("/api/auth/registration", headers={"Host": host}).status_code == 200) is served


def test_a_forgotten_password_is_reset_from_the_computer_itself(auth_client, monkeypatch):
    client, factory = auth_client
    register(client, "alice@example.com")
    login(client, "alice@example.com")
    monkeypatch.setattr(reset_password, "SessionLocal", factory)
    assert reset_password.reset("Alice@example.com", "a new password") and not reset_password.reset("nobody", "a new password")
    assert client.post("/api/auth/refresh").status_code == 401  # signed out in every browser
    assert client.post("/api/auth/login", json={"identifier": "alice@example.com", "password": "a new password"}).status_code == 200


def test_legacy_user_can_be_claimed_only_with_bootstrap_token(auth_client, monkeypatch):
    client, factory = auth_client
    with factory() as db:
        db.add(User(name="Legacy"))
        db.commit()
    monkeypatch.setattr(config, "auth_bootstrap_token", "one-time-bootstrap")
    response = client.post(
        "/api/auth/bootstrap",
        json={
            "identifier": "legacy@example.com",
            "password": "correct horse battery",
            "bootstrap_token": "one-time-bootstrap",
        },
    )
    assert response.status_code == 200
    assert login(client, "legacy@example.com")[0].status_code == 200


def test_expired_wrong_type_and_disabled_tokens_are_rejected(auth_client):
    client, factory = auth_client
    register(client, "alice@example.com")
    with factory() as db:
        user = db.query(User).one()
        user.is_active = False
        db.commit()
        disabled_token = jwt.encode(
            {
                "sub": str(user.id),
                "iat": datetime.now(timezone.utc),
                "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
                "type": "access",
            },
            config.auth_secret_key,
            algorithm="HS256",
        )
    assert (
        client.get(
            "/api/auth/me", headers={"Authorization": f"Bearer {disabled_token}"}
        ).status_code
        == 401
    )
    expired = jwt.encode(
        {
            "sub": "1",
            "iat": datetime.now(timezone.utc) - timedelta(hours=1),
            "exp": datetime.now(timezone.utc) - timedelta(minutes=1),
            "type": "access",
        },
        config.auth_secret_key,
        algorithm="HS256",
    )
    wrong_type = jwt.encode(
        {
            "sub": "1",
            "iat": datetime.now(timezone.utc),
            "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
            "type": "refresh",
        },
        config.auth_secret_key,
        algorithm="HS256",
    )
    assert (
        client.get(
            "/api/auth/me", headers={"Authorization": f"Bearer {expired}"}
        ).status_code
        == 401
    )
    assert (
        client.get(
            "/api/auth/me", headers={"Authorization": f"Bearer {wrong_type}"}
        ).status_code
        == 401
    )


def test_user_owned_task_isolation(auth_client):
    client, factory = auth_client
    register(client, "alice@example.com")
    _, alice_headers = login(client, "alice@example.com")
    register(client, "bob@example.com")
    _, bob_headers = login(client, "bob@example.com")
    created = client.post(
        "/api/tasks",
        headers=alice_headers,
        json={"title": "Alice task", "duration_minutes": 30},
    )
    # An owner can never be named by the client.
    assert client.post("/api/tasks", headers=alice_headers, json={"title": "x", "user_id": 2}).status_code == 422
    task_id = created.json()["id"]
    assert client.get(f"/api/tasks/{task_id}", headers=bob_headers).status_code == 404
    assert (
        client.put(
            f"/api/tasks/{task_id}", headers=bob_headers, json={"title": "stolen"}
        ).status_code
        == 404
    )
    assert (
        client.delete(f"/api/tasks/{task_id}", headers=bob_headers).status_code == 404
    )
    with factory() as db:
        assert (
            db.query(Task).filter(Task.id == task_id, Task.title == "Alice task").one()
        )


def test_same_user_reminder_and_cross_user_reminder_are_isolated(auth_client):
    client, _ = auth_client
    register(client, "alice@example.com")
    _, alice_headers = login(client, "alice@example.com")
    register(client, "bob@example.com")
    _, bob_headers = login(client, "bob@example.com")
    alice_task = client.post(
        "/api/tasks", headers=alice_headers, json={"title": "Alice task"}
    ).json()["id"]
    bob_task = client.post(
        "/api/tasks", headers=bob_headers, json={"title": "Bob task"}
    ).json()["id"]
    payload = {"task_id": alice_task, "reminder_time": "2030-01-01T10:00:00Z"}
    reminder_response = client.post(
        "/api/reminders", headers=alice_headers, json=payload
    )
    assert reminder_response.status_code == 200
    assert (
        client.post(
            "/api/reminders",
            headers=alice_headers,
            json={**payload, "task_id": bob_task},
        ).status_code
        == 404
    )


def test_session_survives_reload_until_logout_or_password_change(auth_client):
    client, _ = auth_client
    register(client, "session@example.com")
    signed_in, headers = login(client, "session@example.com")
    cookie = signed_in.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/api/auth" in cookie
    renewed = client.post("/api/auth/refresh")
    assert renewed.status_code == 200
    fresh = {"Authorization": f"Bearer {renewed.json()['access_token']}"}
    assert client.get("/api/auth/me", headers=fresh).status_code == 200

    # A refresh token is not an access token.
    stolen = client.cookies.get("aura_session")
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {stolen}"}).status_code == 401

    wrong = client.post(
        "/api/auth/password", headers=headers, json={"current_password": "not it", "new_password": "a new long password"}
    )
    assert wrong.status_code == 403
    changed = client.post(
        "/api/auth/password", headers=headers, json={"current_password": "correct horse battery", "new_password": "a new long password"}
    )
    assert changed.status_code == 200
    assert client.post("/api/auth/refresh").status_code == 200
    client.cookies.clear()
    client.cookies.set("aura_session", stolen, path="/api/auth")
    assert client.post("/api/auth/refresh").status_code == 401

    client.cookies.clear()
    client.post("/api/auth/login", json={"identifier": "session@example.com", "password": "a new long password"})
    assert client.post("/api/auth/logout").status_code == 204
    assert client.post("/api/auth/refresh").status_code == 401


def test_cors_is_explicit_and_unauthenticated_websocket_is_rejected(auth_client):
    client, _ = auth_client
    wildcard_configuration = "allow_origins=" + '["*"]'
    assert wildcard_configuration not in str(main.app.user_middleware)
    with pytest.raises(Exception):
        with client.websocket_connect("/ws/notifications"):
            pass
    register(client, "socket@example.com")
    _, headers = login(client, "socket@example.com")
    token = headers["Authorization"].split(" ", 1)[1]
    with client.websocket_connect(f"/ws/notifications?token={token}") as websocket:
        # Validate the public protocol rather than racing the manager's
        # process-local bookkeeping from the TestClient thread.
        assert websocket.receive_json()["type"] == "ready"


def test_reminder_and_document_routes_require_auth(auth_client):
    client, _ = auth_client
    assert client.get("/api/tasks").status_code == 401
    assert client.get("/api/documents").status_code == 401
    assert client.get("/api/export").status_code == 401


def test_reminder_cancellation_is_atomic_and_state_safe(auth_client):
    client, factory = auth_client
    register(client, "cancel@example.com")
    _, headers = login(client, "cancel@example.com")
    task_id = client.post("/api/tasks", headers=headers, json={"title": "Cancel me"}).json()["id"]
    payload = {"task_id": task_id, "reminder_time": "2030-01-01T10:00:00Z"}
    reminder_id = client.post("/api/reminders", headers=headers, json=payload).json()["id"]

    assert client.delete(f"/api/reminders/{reminder_id}", headers=headers).status_code == 200
    assert client.delete(f"/api/reminders/{reminder_id}", headers=headers).status_code == 200

    with factory() as db:
        reminder = db.get(Reminder, reminder_id)
        reminder.status = "processing"
        db.commit()
    assert client.delete(f"/api/reminders/{reminder_id}", headers=headers).status_code == 409

    with factory() as db:
        reminder = db.get(Reminder, reminder_id)
        reminder.status = "sent"
        db.commit()
    assert client.delete(f"/api/reminders/{reminder_id}", headers=headers).status_code == 409
