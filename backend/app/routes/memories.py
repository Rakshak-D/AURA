"""The things AURA has been asked to keep."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..auth import get_current_user_id
from ..database import get_db
from ..models.pydantic_models import MemoryBody
from ..models.sql_models import Memory
from ..services import ledger, memory, undo

router = APIRouter(tags=["memory"])


def _view(row: Memory) -> dict[str, object]:
    return {
        "id": row.id, "content": row.content, "source": row.source, "conversation_id": row.conversation_id,
        "created_at": row.created_at.isoformat(), "updated_at": row.updated_at.isoformat(),
    }


def _owned(db: Session, user_id: int, memory_id: int) -> Memory:
    row = db.query(Memory).filter_by(id=memory_id, user_id=user_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Memory not found")
    return row


@router.get("/memories")
def list_memories(db: Session = Depends(get_db), user_id: int = Depends(get_current_user_id)):
    return [_view(row) for row in memory.all_memories(db, user_id)]


@router.post("/memories", status_code=201)
def add_memory(body: MemoryBody, db: Session = Depends(get_db), user_id: int = Depends(get_current_user_id)):
    row = Memory(user_id=user_id, content=body.content, source="you")
    db.add(row)
    db.commit()
    db.refresh(row)
    return _view(row)


@router.put("/memories/{memory_id}")
def edit_memory(
    memory_id: int, body: MemoryBody, db: Session = Depends(get_db), user_id: int = Depends(get_current_user_id)
):
    row = _owned(db, user_id, memory_id)
    # Once the person has edited it, it is their statement.
    row.content, row.source = body.content, "you"
    db.commit()
    db.refresh(row)
    return _view(row)


@router.delete("/memories/{memory_id}")
def forget(memory_id: int, db: Session = Depends(get_db), user_id: int = Depends(get_current_user_id)):
    row = _owned(db, user_id, memory_id)
    entry = ledger.record(db, user_id, f"Forgot “{row.content}”", undo.removed("memory", row))
    db.delete(row)
    db.commit()
    return {"deleted": memory_id, "undo_id": entry.id}
