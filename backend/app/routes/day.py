"""The day, its fixed commitments, and one-line capture."""

from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..auth import get_current_user
from ..database import get_db
from ..models.pydantic_models import CaptureBody, EventBody, RoutineBody, WhenBody
from ..models.sql_models import Event, Reminder, RoutineEvent, Task, User
from ..services import day as day_service
from ..services import ledger, undo
from ..services.profile import clock_time, local_now, settings_for, waking_hours, zone_for
from ..services.when import capture, describe
from .tasks import local_time, read_phrase

router = APIRouter(tags=["day"])


@router.get("/day")
def read_day(day: date | None = None, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    now = local_now(user)
    current = day or now.date()
    if abs((current - now.date()).days) > 3660:
        raise HTTPException(status_code=422, detail="That date is too far away.")
    items = day_service.items_for(db, user, current)
    opens, closes = waking_hours(user)
    return {
        "date": current.isoformat(),
        "today": now.date().isoformat(),
        "now": now.isoformat(),
        "timezone": str(now.tzinfo),
        "day_start": f"{opens:%H:%M}",
        "day_end": f"{closes:%H:%M}",
        "brief": day_service.brief(user, current, items),
        "items": [item.as_dict() for item in items],
        "free": [
            {"start": begins.isoformat(), "end": ends.isoformat()}
            for begins, ends in day_service.free_slots(items, user, current, after=now, minimum=30)
        ]
        if current >= now.date()
        else [],
        "week": day_service.week_load(db, user, current),
        "ahead": day_service.coming_up(db, user, current) if current == now.date() else [],
        "notices": day_service.notices(db, user) if current == now.date() else [],
    }


# --- one-off events ---------------------------------------------------------


def _event(db: Session, user: User, event_id: int) -> Event:
    row = db.query(Event).filter_by(id=event_id, user_id=user.id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Event not found")
    return row


def _event_view(row: Event) -> dict[str, object]:
    return {
        "id": row.id, "title": row.title, "start": row.start_at.isoformat(), "end": row.end_at.isoformat(),
        "minutes": int((row.end_at - row.start_at).total_seconds() // 60), "location": row.location, "notes": row.notes,
    }


def _write_event(row: Event, body: EventBody, user: User) -> None:
    row.title, row.location, row.notes = body.title, body.location, body.notes
    row.start_at = local_time(body.start, user)
    row.end_at = row.start_at + timedelta(minutes=body.minutes)


@router.get("/events/{event_id}")
def read_event(event_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return _event_view(_event(db, user, event_id))


@router.post("/events", status_code=201)
def create_event(body: EventBody, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = Event(user_id=user.id)
    _write_event(row, body, user)
    db.add(row)
    db.commit()
    db.refresh(row)
    return _event_view(row)


@router.put("/events/{event_id}")
def update_event(
    event_id: int, body: EventBody, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    row = _event(db, user, event_id)
    _write_event(row, body, user)
    db.commit()
    db.refresh(row)
    return _event_view(row)


@router.delete("/events/{event_id}")
def delete_event(event_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = _event(db, user, event_id)
    entry = ledger.record(db, user.id, f"Deleted “{row.title}”", undo.removed("event", row))
    db.delete(row)
    db.commit()
    return {"deleted": event_id, "undo_id": entry.id}


# --- weekly commitments -----------------------------------------------------


def _routine(db: Session, user: User, routine_id: int) -> RoutineEvent:
    row = db.query(RoutineEvent).filter_by(id=routine_id, user_id=user.id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Weekly event not found")
    return row


def _routine_view(row: RoutineEvent) -> dict[str, object]:
    return {
        "id": row.id, "title": row.title, "start_time": row.start_time, "minutes": row.duration_minutes,
        "days": sorted(day_service.repeat_days(row)),
    }


def _write_routine(row: RoutineEvent, body: RoutineBody) -> None:
    row.title, row.start_time, row.duration_minutes = body.title, body.start_time, body.minutes
    row.days_of_week = ",".join(str(day) for day in body.days)


@router.get("/routine")
def list_routine(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    rows = db.query(RoutineEvent).filter_by(user_id=user.id).order_by(RoutineEvent.start_time).all()
    return [_routine_view(row) for row in rows]


@router.post("/routine", status_code=201)
def create_routine(body: RoutineBody, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = RoutineEvent(user_id=user.id, event_type="event")
    _write_routine(row, body)
    db.add(row)
    db.commit()
    db.refresh(row)
    return _routine_view(row)


@router.put("/routine/{routine_id}")
def update_routine(
    routine_id: int, body: RoutineBody, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    row = _routine(db, user, routine_id)
    _write_routine(row, body)
    db.commit()
    db.refresh(row)
    return _routine_view(row)


@router.delete("/routine/{routine_id}")
def delete_routine(routine_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = _routine(db, user, routine_id)
    entry = ledger.record(db, user.id, f"Deleted “{row.title}”, every week", undo.removed("routine", row))
    db.delete(row)
    db.commit()
    return {"deleted": routine_id, "undo_id": entry.id}


# --- one-line capture -------------------------------------------------------

_RHYTHM = {"daily": "every day", "weekdays": "every weekday", "weekly": "every week", "monthly": "every month"}


def _interpret(body: CaptureBody, user: User) -> dict[str, object]:
    """Read a line of plain language. Deterministic, so what is previewed is what is saved."""
    now = local_now(user)
    found = capture(body.text, now)
    if found is None:
        return {"kind": None, "title": "", "when": None, "problem": "Write what it is."}
    kind = body.kind or found.kind
    when, at, has_time, problem = found.when, None, False, None
    if when:
        at, has_time = when.at, when.has_time
    if kind == "reminder":
        if when is None:
            problem = "Say when, for example “tomorrow 9am”."
        else:
            if not has_time:
                usual = clock_time(settings_for(user)["default_reminder_time"], now.time())
                at, has_time = at.replace(hour=usual.hour, minute=usual.minute, second=0, microsecond=0), True
            if at <= now:
                problem = "That time has already passed."
    elif kind == "event":
        if when is None or not has_time:
            problem = "An event needs a day and a time."
        elif when.repeat == "monthly":
            problem = "Monthly events are not supported. A monthly reminder is."
    phrase = None
    if when:
        phrase = describe(at, now, has_time=has_time)
        if when.repeat:
            phrase += f", {_RHYTHM[when.repeat]}"
    return {
        "kind": kind, "title": found.title, "when": phrase, "problem": problem, "priority": found.priority,
        "_at": at, "_has_time": has_time, "_when": when,
    }


def _public(value: dict[str, object]) -> dict[str, object]:
    return {key: item for key, item in value.items() if not key.startswith("_")}


@router.post("/capture/when")
def read_when(body: WhenBody, user: User = Depends(get_current_user)):
    """Read just a time, for fields that accept one in words."""
    when = read_phrase(body.text, user)
    return {"at": when.at.isoformat(), "has_time": when.has_time}


@router.post("/capture/preview")
def preview_capture(body: CaptureBody, user: User = Depends(get_current_user)):
    return _public(_interpret(body, user))


@router.post("/capture", status_code=201)
def save_capture(body: CaptureBody, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    value = _interpret(body, user)
    if value["problem"]:
        raise HTTPException(status_code=422, detail=value["problem"])
    kind, title, when, at = value["kind"], value["title"], value["_when"], value["_at"]
    row: Task | Event | RoutineEvent | Reminder
    if kind == "task":
        row = Task(
            user_id=user.id, title=title, tags="[]", priority=value["priority"],
            duration_minutes=(when.minutes if when and when.minutes else 30),
            due_date=when.deadline().astimezone(timezone.utc) if when else None,
            due_all_day=bool(when and not when.has_time),
            recurring=when.repeat if when and when.repeat in ("daily", "weekly", "monthly") else None,
        )
    elif kind == "event" and when.repeat:
        days = {"daily": range(7), "weekdays": range(5), "weekly": [at.weekday()]}[when.repeat]
        row = RoutineEvent(
            user_id=user.id, title=title, event_type="event", start_time=f"{at:%H:%M}",
            duration_minutes=when.minutes or 60, days_of_week=",".join(str(d) for d in days),
        )
    elif kind == "event":
        start = at.astimezone(timezone.utc)
        row = Event(user_id=user.id, title=title, start_at=start, end_at=start + timedelta(minutes=when.minutes or 60))
    else:
        row = Reminder(
            user_id=user.id, message=title, reminder_time=at.astimezone(timezone.utc),
            timezone=str(zone_for(user)), recurrence=when.repeat,
        )
    db.add(row)
    db.flush()
    stored = "routine" if isinstance(row, RoutineEvent) else kind
    db.commit()
    return {**_public(value), "stored": stored, "id": row.id, "date": _date_of(at)}


def _date_of(at: datetime | None) -> str | None:
    return at.date().isoformat() if at else None
