"""Task operations shared by the HTTP routes and the assistant's tools."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from ..database import utc_now
from ..models.sql_models import Reminder, Task
from .when import end_of_day, next_occurrence

PRIORITY_RANK = {"urgent": 0, "high": 1, "medium": 2, "low": 3}


def owned(db: Session, user_id: int, task_id: int) -> Task | None:
    return db.query(Task).filter_by(id=task_id, user_id=user_id).first()


def open_tasks(db: Session, user_id: int) -> list[Task]:
    """Open tasks, soonest deadline first, then by importance."""
    rows = db.query(Task).filter(Task.user_id == user_id, Task.completed.is_(False)).all()
    far = datetime.max.replace(tzinfo=timezone.utc)
    return sorted(rows, key=lambda t: (t.due_date or far, PRIORITY_RANK.get(t.priority, 2), t.id))


def serialize(task: Task) -> dict[str, object]:
    try:
        tags = json.loads(task.tags or "[]")
    except ValueError:
        tags = []
    return {
        "id": task.id,
        "title": task.title,
        "description": task.description,
        "due_date": task.due_date,
        "due_all_day": bool(task.due_all_day),
        "planned_start": task.planned_start,
        "completed": bool(task.completed),
        "priority": task.priority,
        "category": task.category,
        "duration_minutes": task.duration_minutes,
        "tags": tags if isinstance(tags, list) else [],
        "recurring": task.recurring,
        "created_at": task.created_at,
        "completed_at": task.completed_at,
    }


def set_completed(db: Session, task: Task, done: bool, tz: ZoneInfo) -> Task | None:
    """Complete or reopen a task; completing a repeating one creates the next."""
    if bool(task.completed) == done:
        return None
    now = utc_now()
    task.completed = done
    task.completed_at = now if done else None
    task.updated_at = now
    if not done:
        db.flush()
        return None
    db.query(Reminder).filter(
        Reminder.user_id == task.user_id,
        Reminder.task_id == task.id,
        Reminder.status.in_(["pending", "failed"]),
    ).update({"status": "cancelled", "updated_at": now}, synchronize_session=False)
    follow_up = None
    if task.recurring:
        due = next_occurrence(task.due_date or now, task.recurring, tz)
        # Finishing late schedules the next one ahead, not another overdue copy.
        while due <= now:
            due = next_occurrence(due, task.recurring, tz)
        all_day = task.due_date is None or bool(task.due_all_day)
        if all_day:
            due = end_of_day(due.astimezone(tz)).astimezone(timezone.utc)
        if task.recurring_end_date is None or due <= task.recurring_end_date:
            follow_up = Task(
                user_id=task.user_id,
                title=task.title,
                description=task.description,
                due_date=due,
                due_all_day=all_day,
                priority=task.priority,
                category=task.category,
                duration_minutes=task.duration_minutes,
                tags=task.tags,
                recurring=task.recurring,
                recurring_end_date=task.recurring_end_date,
            )
            db.add(follow_up)
    db.flush()
    return follow_up


def finished_by_day(db: Session, user_id: int, tz: ZoneInfo, days: int = 14) -> list[dict[str, object]]:
    today = datetime.now(tz).date()
    counts = {today - timedelta(days=offset): 0 for offset in range(days)}
    since = utc_now() - timedelta(days=days + 1)
    for (value,) in db.query(Task.completed_at).filter(
        Task.user_id == user_id, Task.completed.is_(True), Task.completed_at >= since
    ):
        day = value.astimezone(tz).date()
        if day in counts:
            counts[day] += 1
    return [{"date": day.isoformat(), "count": counts[day]} for day in sorted(counts)]
