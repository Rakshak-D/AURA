"""Reminders: set, snooze, dismiss, cancel."""

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import and_, or_, update
from sqlalchemy.orm import Session

from ..auth import get_current_user_id
from ..database import get_db, utc_now
from ..models.pydantic_models import ReminderCreate, SnoozeBody
from ..models.sql_models import Reminder, Task

router = APIRouter(tags=["reminders"])


def _view(row: Reminder) -> dict[str, object]:
    return {
        "id": row.id,
        "text": row.message or (row.task.title if row.task else "Reminder"),
        "task_id": row.task_id,
        "at": row.reminder_time.isoformat(),
        "recurrence": row.recurrence,
        "status": row.status,
        "acknowledged": row.acknowledged_at is not None,
    }


def _owned(db: Session, user_id: int, reminder_id: int) -> Reminder:
    row = db.query(Reminder).filter_by(id=reminder_id, user_id=user_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Reminder not found")
    return row


@router.get("/reminders")
def list_reminders(db: Session = Depends(get_db), user_id: int = Depends(get_current_user_id)):
    """What is coming, plus anything delivered recently and not yet dismissed."""
    rows = (
        db.query(Reminder)
        .filter(
            Reminder.user_id == user_id,
            or_(
                Reminder.status.in_(["pending", "processing", "failed"]),
                and_(
                    Reminder.status == "sent",
                    Reminder.acknowledged_at.is_(None),
                    Reminder.reminder_time >= utc_now() - timedelta(days=2),
                ),
            ),
        )
        .order_by(Reminder.reminder_time)
        .all()
    )
    return [_view(row) for row in rows]


@router.post("/reminders")
def add_reminder(body: ReminderCreate, db: Session = Depends(get_db), user_id: int = Depends(get_current_user_id)):
    if body.task_id is not None:
        if db.query(Task.id).filter_by(id=body.task_id, user_id=user_id).first() is None:
            raise HTTPException(status_code=404, detail="Task not found")
    elif body.message is None:
        raise HTTPException(status_code=422, detail="Say what to be reminded of.")
    row = Reminder(
        user_id=user_id, task_id=body.task_id, message=body.message, reminder_time=body.reminder_time,
        timezone=body.timezone, recurrence=body.recurrence,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"status": "persisted", **{key: value for key, value in _view(row).items() if key != "status"}}


@router.post("/reminders/{reminder_id}/snooze")
def snooze_reminder(
    reminder_id: int, body: SnoozeBody, db: Session = Depends(get_db), user_id: int = Depends(get_current_user_id)
):
    """Dismiss this one and set another a little later."""
    row = _owned(db, user_id, reminder_id)
    if row.status == "pending":
        raise HTTPException(status_code=409, detail="This reminder has not gone off yet.")
    row.acknowledged_at = utc_now()
    # The repeat already has its own next entry, so a snooze happens once.
    later = Reminder(
        user_id=user_id, task_id=row.task_id, message=row.message, timezone=row.timezone,
        reminder_time=utc_now() + timedelta(minutes=body.minutes),
    )
    db.add(later)
    db.commit()
    db.refresh(later)
    return _view(later)


@router.post("/reminders/{reminder_id}/acknowledge")
def acknowledge_reminder(
    reminder_id: int, db: Session = Depends(get_db), user_id: int = Depends(get_current_user_id)
):
    row = _owned(db, user_id, reminder_id)
    row.acknowledged_at = row.acknowledged_at or utc_now()
    db.commit()
    return _view(row)


@router.delete("/reminders/{reminder_id}")
def cancel_reminder(reminder_id: int, db: Session = Depends(get_db), user_id: int = Depends(get_current_user_id)):
    # Conditional update: a reminder being delivered right now cannot be cancelled underneath it.
    result = db.execute(
        update(Reminder)
        .where(
            Reminder.id == reminder_id, Reminder.user_id == user_id, Reminder.status.in_(["pending", "failed"])
        )
        .values(status="cancelled")
    )
    db.commit()
    if result.rowcount != 1 and _owned(db, user_id, reminder_id).status != "cancelled":
        raise HTTPException(status_code=409, detail="Reminder cannot be cancelled in its current state")
    return {"status": "cancelled", "id": reminder_id}
