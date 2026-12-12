"""Upgrading existing databases, the day's arithmetic, and the library."""

from datetime import date, datetime, timedelta, timezone
from io import BytesIO

import pytest
from sqlalchemy import create_engine, text

from backend.app import database
from backend.app.models.sql_models import Base, Event, Reminder, RoutineEvent, Task, User
from backend.app.services import day, library

from assistant_support import configure_chat

NEW_TABLES = ("agent_actions", "agent_runs", "conversations", "memories", "events", "document_chunks")
NEW_COLUMNS = {
    "tasks": ("due_all_day", "planned_start"),
    "reminders": ("message", "recurrence", "acknowledged_at"),
    "chat_history": ("conversation_id",),
}


def test_version_6_upgrade_keeps_everything_and_leaves_a_backup(tmp_path, monkeypatch):
    path = tmp_path / "aura.db"
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    Base.metadata.create_all(engine)
    with engine.begin() as db:
        # Take the current schema back to what version 6 had.
        for trigger in db.execute(text("SELECT name FROM sqlite_master WHERE type='trigger'")).scalars().all():
            db.execute(text(f"DROP TRIGGER {trigger}"))
        db.execute(text("DROP TABLE document_chunks_fts"))
        for table in NEW_TABLES:
            db.execute(text(f"DROP TABLE {table}"))
        db.execute(text("DROP INDEX IF EXISTS ix_chat_history_conversation_id"))
        for table, columns in NEW_COLUMNS.items():
            for column in columns:
                db.execute(text(f"ALTER TABLE {table} DROP COLUMN {column}"))
        db.execute(text("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)"))
        db.execute(text("DELETE FROM schema_version"))
        db.execute(text("INSERT INTO schema_version VALUES (6)"))
        db.execute(text("INSERT INTO users(id,name,preferences,settings,created_at,is_active) VALUES (1,'A','{}','{}','2026-01-01 00:00:00',1)"))
        db.execute(text(
            "INSERT INTO chat_history(user_id,role,content,meta_data,timestamp) "
            "VALUES (1,'user','what&#x27;s in the lighthouse','{}','2026-01-01 00:00:00')"
        ))
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database.config, "db_path", path)
    monkeypatch.setattr(database.config, "database_url", None)
    for _ in range(2):  # running it again must change nothing
        database.init_db()
    assert database.schema_status(engine)["ready"]
    with engine.connect() as db:
        row = db.execute(text(
            "SELECT h.content, c.title FROM chat_history h JOIN conversations c ON c.id = h.conversation_id"
        )).one()
        assert tuple(row) == ("what's in the lighthouse", "Earlier conversation")
    engine.dispose()
    assert list(tmp_path.glob("aura.before-v7*"))


# --- the day ----------------------------------------------------------------


@pytest.fixture
def person(isolated_runtime):
    with isolated_runtime() as db:
        user = User(name="Asha", settings={"timezone": "Asia/Kolkata", "day_start": "08:00", "day_end": "20:00"})
        db.add(user)
        db.commit()
        yield db, user


def _far_monday() -> date:
    today = date.today() + timedelta(days=30)
    return today + timedelta(days=-today.weekday() % 7)


def test_a_day_is_read_on_the_persons_own_clock(person):
    db, user = person
    monday = _far_monday()
    # 00:30 in Kolkata is still the previous evening in UTC.
    start = datetime(monday.year, monday.month, monday.day, tzinfo=timezone.utc) - timedelta(hours=5)
    db.add(Event(user_id=user.id, title="Night train", start_at=start, end_at=start + timedelta(hours=1)))
    db.add(RoutineEvent(user_id=user.id, title="Class", event_type="event", start_time="09:00", duration_minutes=60, days_of_week="0"))
    db.commit()
    assert [(i.title, f"{i.start:%H:%M}") for i in day.items_for(db, user, monday)] == [("Night train", "00:30"), ("Class", "09:00")]
    assert day.items_for(db, user, monday - timedelta(days=1)) == []


def test_free_time_skips_commitments_and_clashes_are_marked(person):
    db, user = person
    monday = _far_monday()
    at = datetime(monday.year, monday.month, monday.day, 4, 30, tzinfo=timezone.utc)  # 10:00 local
    db.add(Event(user_id=user.id, title="A", start_at=at, end_at=at + timedelta(hours=2)))
    db.add(Event(user_id=user.id, title="B", start_at=at + timedelta(hours=1), end_at=at + timedelta(hours=3)))
    db.commit()
    items = day.items_for(db, user, monday)
    assert all(item.clashes for item in items)
    free = [(f"{a:%H:%M}", f"{b:%H:%M}") for a, b in day.free_slots(items, user, monday)]
    assert free == [("08:00", "10:00"), ("13:00", "20:00")]
    assert f"{day.find_slot(db, user, 150, first=monday):%H:%M}" == "13:00"


def test_notices_offer_time_only_while_it_is_needed(person):
    db, user = person
    task = Task(user_id=user.id, title="Tax return", tags="[]", duration_minutes=60,
                due_date=datetime.now(timezone.utc) + timedelta(days=2))
    db.add(task)
    db.commit()
    notice = day.notices(db, user)[0]
    assert "Tax return" in notice["text"] and notice["actions"][0]["op"] == "plan"
    task.planned_start = datetime.fromisoformat(notice["actions"][0]["start"])
    db.commit()
    assert day.notices(db, user) == []


def test_capture_saves_what_it_previewed(chat_api):
    client, headers, factory, _ = chat_api
    client.put("/api/settings", headers=headers, json={"timezone": "Asia/Kolkata"})
    for line, kind in (("Call the plumber tomorrow !", "task"), ("Dentist tomorrow 3pm", "event"), ("remind me to stretch tomorrow 4pm", "reminder")):
        seen = client.post("/api/capture/preview", headers=headers, json={"text": line}).json()
        saved = client.post("/api/capture", headers=headers, json={"text": line}).json()
        assert seen["kind"] == saved["stored"] == kind
        assert seen["when"] == saved["when"]
    with factory() as db:
        assert db.query(Task).one().priority == "high"
        assert db.query(Event).one().start_at.strftime("%H:%M") == "09:30"
        assert db.query(Reminder).one().message == "Stretch"


def test_deleting_by_hand_can_be_undone_with_its_reminders(chat_api):
    client, headers, factory, _ = chat_api
    task = client.post("/api/tasks", headers=headers, json={"title": "Pack", "due": "tomorrow"}).json()
    client.post("/api/reminders", headers=headers, json={"task_id": task["id"], "reminder_time": "2030-01-01T10:00:00Z"})
    undo_id = client.delete(f"/api/tasks/{task['id']}", headers=headers).json()["undo_id"]
    assert client.post(f"/api/ledger/{undo_id}/undo", headers=headers).status_code == 200
    with factory() as db:
        assert (db.query(Task).one().title, db.query(Reminder).count()) == ("Pack", 1)


# --- the library ------------------------------------------------------------


def test_unreadable_files_are_refused_rather_than_stored(chat_api):
    client, headers, _, _ = chat_api
    for name, body, kind in (("a.pdf", b"not a pdf", "application/pdf"), ("b.txt", b"   ", "text/plain"), ("c.docx", b"zip?", "application/octet-stream")):
        assert client.post("/api/documents", headers=headers, files={"file": (name, body, kind)}).status_code == 422
    assert client.get("/api/documents", headers=headers).json() == []


def test_word_headings_become_locators(chat_api):
    from docx import Document as Docx

    parsed = Docx()
    parsed.add_heading("Warranty", level=1)
    parsed.add_paragraph("Covers parts for three years.")
    raw = BytesIO()
    parsed.save(raw)
    client, headers, _, _ = chat_api
    added = client.post("/api/documents", headers=headers, files={"file": ("w.docx", raw.getvalue(), "application/octet-stream")})
    assert added.status_code == 201, added.text
    found = client.get("/api/search?q=parts covered", headers=headers).json()["documents"]
    assert found[0]["locator"] == "Warranty"


def test_passages_cover_the_whole_text():
    words = " ".join(f"word{i}" for i in range(2000))
    found = {word for _, passage in library.split_passages(words) for word in passage.split()}
    assert found == set(words.split())


@pytest.mark.parametrize("query", ['"', "a OR", "NEAR(", "col:x", "*", "' ; DROP TABLE tasks --"])
def test_search_text_is_never_query_syntax(chat_api, query):
    client, headers, _, _ = chat_api
    client.post("/api/documents", headers=headers, files={"file": ("a.txt", b"plain words", "text/plain")})
    assert client.get("/api/search", params={"q": query}, headers=headers).status_code == 200


def test_library_is_private_and_meaning_search_uses_the_chosen_model(chat_api):
    client, headers, _, service = chat_api
    connection = configure_chat(client, headers)
    client.put("/api/settings/models/roles/embedding", headers=headers, json={"connection_id": connection["id"], "model_id": "nomic-embed-text"})
    added = client.post("/api/documents", headers=headers, files={"file": ("a.txt", b"The harbour opens at dawn", "text/plain")}).json()
    assert client.get("/api/documents", headers=headers).json()[0]["embedded"] == 1
    assert any(request["url"].endswith("/api/embed") for request in service.transport.requests)

    other = {"identifier": "other@example.test", "password": "synthetic-password-123"}
    client.post("/api/auth/register", json=other)
    token = client.post("/api/auth/login", json=other).json()["access_token"]
    stranger = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/search?q=harbour", headers=stranger).json()["documents"] == []
    assert client.get(f"/api/documents/{added['id']}", headers=stranger).status_code == 404
    assert client.delete(f"/api/documents/{added['id']}", headers=stranger).status_code == 404
