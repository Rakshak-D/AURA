"""Everything AURA holds about a person, in one readable file."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..auth import get_current_user
from ..database import get_db
from ..models.sql_models import (
    AgentAction,
    ChatHistory,
    Conversation,
    Document,
    Event,
    Memory,
    Reminder,
    RoutineEvent,
    Task,
    User,
)
from ..services.undo import snapshot

router = APIRouter(tags=["export"])

_TABLES = {
    "tasks": Task,
    "events": Event,
    "routine_events": RoutineEvent,
    "reminders": Reminder,
    "memories": Memory,
    "conversations": Conversation,
    "chat_history": ChatHistory,
    "documents": Document,
    "ledger": AgentAction,
}
_PRIVATE = {"user_id", "stored_path", "undo", "indexing_error"}


@router.get("/export")
def export_data(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    data: dict[str, object] = {
        "user": {"name": user.name, "settings": user.settings, "created_at": user.created_at.isoformat()}
    }
    for name, model in _TABLES.items():
        rows = db.query(model).filter_by(user_id=user.id).order_by(model.id)
        data[name] = [{k: v for k, v in snapshot(row).items() if k not in _PRIVATE} for row in rows]
    return data
