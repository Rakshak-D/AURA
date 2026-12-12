"""Tasks: list, change, plan, finish."""

import json
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..auth import get_current_user
from ..database import get_db
from ..models.pydantic_models import PlanBody, TaskCreate, TaskFields, TaskUpdate
from ..models.sql_models import Task, User
from ..services import day as day_service
from ..services import ledger, undo
from ..services import tasks as service
from ..services.profile import local_now, zone_for
from ..services.when import end_of_day, parse_when

router = APIRouter(tags=["tasks"])


def _owned(db: Session, user: User, task_id: int) -> Task:
    task = service.owned(db, user.id, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


def local_time(value: datetime, user: User) -> datetime:
    """A time without an offset means the person's own clock."""
    return (value if value.tzinfo else value.replace(tzinfo=zone_for(user))).astimezone(timezone.utc)


def read_phrase(phrase: str, user: User):
    when = parse_when(phrase, local_now(user))
    if when is None:
        raise HTTPException(status_code=422, detail=f"“{phrase}” is not a time I can read. Try “friday 3pm”.")
    return when


def _apply(task: Task, body: TaskFields, user: User) -> None:
    given = body.model_fields_set
    if "due" in given:
        if not body.due:
            task.due_date, task.due_all_day, task.recurring = None, False, None
        else:
            when = read_phrase(body.due, user)
            task.due_date, task.due_all_day = when.deadline().astimezone(timezone.utc), not when.has_time
            if when.repeat in ("daily", "weekly", "monthly"):
                task.recurring = when.repeat
    elif "due_date" in given:
        all_day = bool(body.due_all_day)
        due = body.due_date
        if due is not None and all_day:
            due = end_of_day(local_time(due, user).astimezone(zone_for(user)))
        task.due_date = local_time(due, user) if due is not None else None
        task.due_all_day = all_day and due is not None
    for name in ("description", "recurring"):
        if name in given:
            setattr(task, name, getattr(body, name))
    for name in ("priority", "category", "duration_minutes"):
        if getattr(body, name) is not None:
            setattr(task, name, getattr(body, name))
    if body.tags is not None:
        task.tags = json.dumps(list(dict.fromkeys(tag.strip()[:40] for tag in body.tags if tag.strip())))


@router.get("/tasks")
def list_tasks(
    completed: bool | None = None,
    priority: str | None = None,
    tag: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    rows = service.open_tasks(db, user.id) if completed is not True else []
    if completed is not False:
        rows = rows + (
            db.query(Task).filter_by(user_id=user.id, completed=True).order_by(Task.completed_at.desc()).limit(200).all()
        )
    result = [service.serialize(row) for row in rows if priority is None or row.priority == priority]
    return [item for item in result if tag is None or tag in item["tags"]]


@router.post("/tasks", status_code=201)
def create_task(body: TaskCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    task = Task(user_id=user.id, title=body.title, tags="[]", recurring_end_date=body.recurring_end_date)
    _apply(task, body, user)
    db.add(task)
    db.commit()
    db.refresh(task)
    return service.serialize(task)


@router.get("/tasks/{task_id}")
def read_task(task_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return service.serialize(_owned(db, user, task_id))


@router.put("/tasks/{task_id}")
def update_task(
    task_id: int, body: TaskUpdate, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    task = _owned(db, user, task_id)
    if body.title:
        task.title = body.title
    _apply(task, body, user)
    undo_id = None
    if body.completed is not None and body.completed != bool(task.completed):
        before = undo.snapshot(task, ["completed", "completed_at"])
        follow_up = service.set_completed(db, task, body.completed, zone_for(user))
        db.refresh(task)
        if body.completed:
            inverse = [undo.changed("task", task, before)]
            if follow_up is not None:
                inverse.append(undo.created("task", follow_up))
            undo_id = ledger.record(db, user.id, f"Finished “{task.title}”", inverse).id
    db.commit()
    db.refresh(task)
    return {**service.serialize(task), "undo_id": undo_id}


@router.post("/tasks/{task_id}/plan")
def plan_task(task_id: int, body: PlanBody, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Set aside time for a task; AURA finds the slot unless one is given."""
    task = _owned(db, user, task_id)
    minutes = body.minutes or task.duration_minutes
    if body.clear:
        task.planned_start = None
        db.commit()
        db.refresh(task)
        return {**service.serialize(task), "clashes": []}
    if body.start is not None:
        start = local_time(body.start, user)
    else:
        now = local_now(user)
        limit = task.due_date if task.due_date and task.due_date > now else None
        when = read_phrase(body.when, user) if body.when else None
        if when and when.has_time:
            start = when.at
        elif when:
            start = day_service.find_slot(db, user, minutes, first=when.day, before=end_of_day(when.at), horizon=1)
        else:
            start = day_service.find_slot(db, user, minutes, before=limit)
        if start is None:
            raise HTTPException(
                status_code=409, detail=f"There is no free {day_service.spoken(minutes)} then. Try another day or less time."
            )
    task.planned_start, task.duration_minutes = start.astimezone(timezone.utc), minutes
    db.commit()
    db.refresh(task)
    clashes = day_service.overlapping(
        db, user, task.planned_start, task.planned_start + timedelta(minutes=minutes), ignore=("work", task.id)
    )
    return {**service.serialize(task), "clashes": [item.title for item in clashes]}


@router.delete("/tasks/{task_id}")
def delete_task(task_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    task = _owned(db, user, task_id)
    title = task.title
    entry = ledger.record(db, user.id, f"Deleted “{title}”", ledger.delete_task(db, task))
    db.commit()
    return {"deleted": task_id, "undo_id": entry.id}
