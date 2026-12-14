"""Transport and privacy guarantees of the streamed conversation endpoint."""

from __future__ import annotations

import pytest

from backend.app.agent.engine import NO_MODEL
from backend.app.models.sql_models import AgentRun, ChatHistory, Conversation

from assistant_support import configure_chat as _configure_chat
from assistant_support import events as _events


def _send(client, headers, message, **extra):
    return client.post("/api/chat/stream", headers=headers, json={"message": message, **extra})


def test_reply_streams_and_both_sides_are_kept(chat_api):
    client, headers, _factory, service = chat_api
    _configure_chat(client, headers)
    response = _send(client, headers, "Hello <there> & welcome")
    assert response.headers["content-type"].startswith("text/event-stream")
    events = _events(response.text)
    assert events[0][0] == "started" and events[-1] == ("done", events[-1][1])
    assert "".join(data["text"] for name, data in events if name == "delta") == "Synthetic stream response."
    thread = client.get(f"/api/conversations/{events[0][1]['conversation_id']}", headers=headers).json()
    # Stored exactly as written; escaping belongs to rendering.
    assert [m["parts"][0]["text"] for m in thread["messages"]] == [
        "Hello <there> & welcome", "Synthetic stream response.",
    ]
    assert service.transport.streams_opened == service.transport.streams_closed == 1


def test_without_a_model_the_reply_says_so(chat_api):
    client, headers, _factory, service = chat_api
    events = _events(_send(client, headers, "Hello").text)
    assert events[-1][0] == "failed"
    assert (events[-1][1]["code"], events[-1][1]["message"]) == ("no_model", NO_MODEL)
    assert service.transport.requests == []


def test_stream_requires_authentication(chat_api):
    client, *_ = chat_api
    assert client.post("/api/chat/stream", json={"message": "hi"}).status_code == 401


def test_earlier_turns_reach_the_model_but_other_conversations_do_not(chat_api):
    client, headers, _factory, service = chat_api
    _configure_chat(client, headers)
    first = _events(_send(client, headers, "My boat is called Petrel").text)[0][1]["conversation_id"]
    _send(client, headers, "SECRET-OF-ANOTHER-THREAD")
    _send(client, headers, "What is it called?", conversation_id=first)
    sent = service.transport.requests[-1]["body"]
    sent = sent.decode() if isinstance(sent, bytes) else sent
    assert "Petrel" in sent
    assert "SECRET-OF-ANOTHER-THREAD" not in sent


def test_conversations_belong_to_one_person(chat_api):
    client, headers, _factory, _service = chat_api
    _configure_chat(client, headers)
    mine = _events(_send(client, headers, "private words").text)[0][1]["conversation_id"]
    other = {"identifier": "other@example.test", "password": "synthetic-password-123"}
    client.post("/api/auth/register", json=other)
    token = client.post("/api/auth/login", json=other).json()["access_token"]
    stranger = {"Authorization": f"Bearer {token}"}
    assert client.get(f"/api/conversations/{mine}", headers=stranger).status_code == 404
    assert client.delete(f"/api/conversations/{mine}", headers=stranger).status_code == 404
    assert _send(client, stranger, "hello", conversation_id=mine).status_code == 404
    assert client.get("/api/conversations", headers=stranger).json() == []


def test_interrupted_reply_is_reported_and_marked_unfinished(chat_api):
    client, headers, factory, _service = chat_api
    _configure_chat(client, headers)
    events = _events(_send(client, headers, "SYNTHETIC_STREAM_INTERRUPTED").text)
    assert events[-1][0] == "failed" and events[-1][1]["partial"] is True
    with factory() as db:
        assert db.query(AgentRun).one().status == "failed"
        reply = db.query(ChatHistory).filter_by(role="assistant").one()
        assert (reply.content, reply.meta_data["state"]) == ("partial", "failed")


@pytest.mark.parametrize(
    ("marker", "code"),
    [("SYNTHETIC_AUTH_FAILURE", "authentication_failed"), ("SYNTHETIC_MODEL_MISSING", "model_unavailable"),
     ("SYNTHETIC_UNAVAILABLE", "unavailable")],
)
def test_provider_failures_are_normalized(chat_api, marker, code):
    client, headers, _factory, _service = chat_api
    _configure_chat(client, headers)
    events = _events(_send(client, headers, marker).text)
    assert (events[-1][0], events[-1][1]["code"]) == ("failed", code)


def test_cloud_is_blocked_before_any_request_while_local_only(chat_api):
    client, headers, _factory, service = chat_api
    _configure_chat(client, headers, "openai_compatible", "https://api.example.test/v1", "gpt-test")
    events = _events(_send(client, headers, "Cloud must stay blocked.").text)
    assert (events[-1][0], events[-1][1]["code"]) == ("failed", "local_only_blocked")
    assert service.transport.requests == []


def test_cloud_key_goes_only_in_the_provider_header(chat_api):
    client, headers, _factory, service = chat_api
    connection = _configure_chat(client, headers, "openai_compatible", "https://api.example.test/v1", "gpt-test")
    client.put("/api/settings/models/local-only", headers=headers, json={"enabled": False})
    secret = "SYNTHETIC-CLOUD-KEY-NEVER-RETURN"
    client.put(
        f"/api/settings/models/connections/{connection['id']}/credential", headers=headers, json={"api_key": secret}
    )
    response = _send(client, headers, "Hello")
    assert _events(response.text)[-1][0] == "done"
    assert secret not in response.text
    request = service.transport.requests[-1]
    assert request["headers"]["authorization"] == f"Bearer {secret}"
    assert secret not in str(request["body"])
    assert secret not in client.get("/api/export", headers=headers).text


def test_deleting_a_conversation_removes_its_words(chat_api):
    client, headers, factory, _service = chat_api
    _configure_chat(client, headers)
    mine = _events(_send(client, headers, "forget this").text)[0][1]["conversation_id"]
    assert client.delete(f"/api/conversations/{mine}", headers=headers).status_code == 200
    with factory() as db:
        assert db.query(ChatHistory).count() == db.query(Conversation).count() == 0


def test_unknown_request_fields_are_refused(chat_api):
    client, headers, *_ = chat_api
    assert _send(client, headers, "hi", context={"hidden": "x"}).status_code == 422
    assert _send(client, headers, "hi", focus={"kind": "task", "id": 1, "user_id": 2}).status_code == 422
