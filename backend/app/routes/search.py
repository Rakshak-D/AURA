"""One search across everything the person has put into AURA."""

from fastapi import APIRouter, Depends
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..auth import get_current_user_id
from ..database import get_db
from ..models.sql_models import Event, Memory, Task
from ..providers.service import ProviderService, get_provider_service
from ..services import library
from ..services.memory import search_conversations

router = APIRouter(tags=["search"])


def _like(column, query: str):
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return column.ilike(f"%{escaped}%", escape="\\")


@router.get("/search")
async def search_all(
    q: str = "",
    db: Session = Depends(get_db),
    user_id: int = Depends(get_current_user_id),
    service: ProviderService = Depends(get_provider_service),
):
    query = q.strip()[:200]
    if not query:
        return {"tasks": [], "events": [], "documents": [], "memories": [], "conversations": []}
    tasks = (
        db.query(Task)
        .filter(Task.user_id == user_id, or_(_like(Task.title, query), _like(Task.description, query)))
        .order_by(Task.completed, Task.due_date)
        .limit(8)
    )
    events = (
        db.query(Event)
        .filter(Event.user_id == user_id, or_(_like(Event.title, query), _like(Event.location, query)))
        .order_by(Event.start_at.desc())
        .limit(5)
    )
    memories = db.query(Memory).filter(Memory.user_id == user_id, _like(Memory.content, query)).limit(5)
    passages = await library.search(db, user_id, query, service, limit=5)
    return {
        "tasks": [
            {
                "id": t.id, "title": t.title, "completed": bool(t.completed),
                "due_date": t.due_date.isoformat() if t.due_date else None, "due_all_day": bool(t.due_all_day),
            }
            for t in tasks
        ],
        "events": [{"id": e.id, "title": e.title, "start": e.start_at.isoformat()} for e in events],
        "documents": [{**p, "text": p["text"][:240]} for p in passages],
        "memories": [{"id": m.id, "content": m.content} for m in memories],
        "conversations": [
            {**c, "text": c["text"][:200], "at": c["at"].isoformat()}
            for c in search_conversations(db, user_id, query, limit=5)
        ],
    }
