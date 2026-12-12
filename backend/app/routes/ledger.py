"""What was changed, by whom, and how to take it back."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..agent.engine import action_view
from ..auth import get_current_user
from ..database import get_db, utc_now
from ..models.sql_models import AgentAction, AgentRun, User
from ..services import undo
from ..services.ledger import BY_PERSON
from ..services.profile import zone_for
from ..services.tasks import finished_by_day

router = APIRouter(tags=["ledger"])


@router.get("/ledger")
def read_ledger(
    before: int | None = None, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    query = (
        db.query(AgentAction, AgentRun.conversation_id)
        .outerjoin(AgentRun, AgentRun.id == AgentAction.run_id)
        .filter(AgentAction.user_id == user.id, AgentAction.kind != "read")
    )
    if before is not None:
        query = query.filter(AgentAction.id < before)
    rows = query.order_by(AgentAction.id.desc()).limit(61).all()
    return {
        "entries": [
            {**action_view(action), "by": "you" if action.tool == BY_PERSON else "aura", "conversation_id": conversation}
            for action, conversation in rows[:60]
        ],
        "more": len(rows) > 60,
        "finished": finished_by_day(db, user.id, zone_for(user)),
    }


@router.post("/ledger/{action_id}/undo")
def undo_action(action_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    action = db.query(AgentAction).filter_by(id=action_id, user_id=user.id).first()
    if action is None:
        raise HTTPException(status_code=404, detail="Entry not found")
    if action.status != "done" or action.undo is None:
        raise HTTPException(status_code=409, detail="This cannot be undone.")
    try:
        undo.apply(db, user.id, action.undo)
    except undo.UndoConflict as conflict:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(conflict)) from None
    action.status, action.decided_at = "undone", utc_now()
    db.commit()
    return action_view(action)
