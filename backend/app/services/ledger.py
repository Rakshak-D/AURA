"""One history for changes worth undoing, whoever made them."""

from __future__ import annotations

from sqlalchemy.orm import Session

from ..database import utc_now
from ..models.sql_models import AgentAction, Reminder, Task
from . import undo

BY_PERSON = "you"


def record(db: Session, user_id: int, summary: str, inverse: object) -> AgentAction:
    """Note something the person did directly, so it can be undone like the rest."""
    action = AgentAction(
        user_id=user_id, tool=BY_PERSON, kind="write", summary=summary[:400], status="done",
        result={"changed": True}, undo=inverse, decided_at=utc_now(),
    )
    db.add(action)
    db.flush()
    return action


def delete_task(db: Session, task: Task) -> list[dict[str, object]]:
    """Delete a task, returning an inverse that includes what the cascade removes."""
    attached = db.query(Reminder).filter_by(user_id=task.user_id, task_id=task.id).all()
    children = db.query(Task).filter_by(user_id=task.user_id, parent_task_id=task.id).all()
    # undo.apply runs last to first, so the parent must come last.
    inverse = [undo.removed("reminder", r) for r in attached] + [undo.removed("task", t) for t in children]
    inverse.append(undo.removed("task", task))
    db.delete(task)
    db.flush()
    return inverse
