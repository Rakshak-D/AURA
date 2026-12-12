"""Record and apply the inverse of a change.

An inverse refuses to run when the thing has since been edited, so undoing an
old action can never silently discard newer work.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from ..database import UTCDateTime
from ..models.sql_models import Event, Memory, Reminder, RoutineEvent, Task

MODELS = {"task": Task, "event": Event, "reminder": Reminder, "routine": RoutineEvent, "memory": Memory}


class UndoConflict(ValueError):
    """The affected record no longer matches what the action left behind."""


def _plain(value):
    return value.isoformat() if isinstance(value, datetime) else value


def snapshot(row, fields=None) -> dict[str, object]:
    names = fields or [column.key for column in row.__table__.columns]
    return {name: _plain(getattr(row, name)) for name in names}


def _typed(model, values: dict[str, object]) -> dict[str, object]:
    columns = model.__table__.columns
    return {
        name: datetime.fromisoformat(value)
        if isinstance(columns[name].type, UTCDateTime) and isinstance(value, str)
        else value
        for name, value in values.items()
    }


def created(kind: str, row) -> dict[str, object]:
    return {"op": "delete", "kind": kind, "id": row.id}


def changed(kind: str, row, before: dict[str, object]) -> dict[str, object]:
    return {"op": "set", "kind": kind, "id": row.id, "before": before, "after": snapshot(row, list(before))}


def removed(kind: str, row) -> dict[str, object]:
    return {"op": "insert", "kind": kind, "row": snapshot(row)}


def apply(db: Session, user_id: int, inverse: dict | list) -> None:
    """Apply one inverse, or a list of them from last to first."""
    if isinstance(inverse, list):
        for item in reversed(inverse):
            apply(db, user_id, item)
        return
    model = MODELS[inverse["kind"]]
    if inverse["op"] == "insert":
        values = _typed(model, inverse["row"])
        if values["user_id"] != user_id or db.get(model, values["id"]) is not None:
            raise UndoConflict("That item already exists again.")
        db.add(model(**values))
        db.flush()
        return
    row = db.query(model).filter_by(id=inverse["id"], user_id=user_id).first()
    if row is None:
        raise UndoConflict("That item no longer exists.")
    if inverse["op"] == "delete":
        db.delete(row)
    else:
        if snapshot(row, list(inverse["after"])) != inverse["after"]:
            raise UndoConflict("It has been changed since, so undoing would lose that edit.")
        for name, value in _typed(model, inverse["before"]).items():
            setattr(row, name, value)
    db.flush()
