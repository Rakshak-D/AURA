"""Conversations with the assistant, streamed as server-sent events."""

import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..agent import engine
from ..auth import get_current_user_id
from ..database import get_db
from ..models.pydantic_models import ChatMessage, ConversationPatch, DecisionBody
from ..models.sql_models import AgentAction, AgentRun, ChatHistory, Conversation
from ..providers.service import ProviderService, get_provider_service
from ..utils.security import limiter

router = APIRouter(tags=["conversation"])


class EventStream(StreamingResponse):
    """Closes the run the moment the reader goes away, so nothing works unseen."""

    def __init__(self, events) -> None:
        self._events = events
        super().__init__(
            self._encode(), media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    async def _encode(self):
        async for event in self._events:
            kind = event.pop("type")
            yield f"event: {kind}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n".encode()

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.body_iterator.aclose()
            await self._events.aclose()


def _owned(db: Session, user_id: int, conversation_id: int) -> Conversation:
    row = db.query(Conversation).filter_by(id=conversation_id, user_id=user_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return row


def _refuse_if_busy(conversation_id: int) -> None:
    if engine.is_busy(conversation_id):
        raise HTTPException(status_code=409, detail="Still answering the last message.")


@router.post("/chat/stream")
@limiter.limit("40/minute")
async def send_message(
    request: Request,
    body: ChatMessage,
    db: Session = Depends(get_db),
    user_id: int = Depends(get_current_user_id),
    service: ProviderService = Depends(get_provider_service),
):
    if body.conversation_id is None:
        conversation = Conversation(user_id=user_id)
        db.add(conversation)
        db.commit()
        conversation_id = conversation.id
    else:
        conversation_id = _owned(db, user_id, body.conversation_id).id
    _refuse_if_busy(conversation_id)
    run = engine.Run(user_id, conversation_id, service)
    # "Yes" typed under a question is an answer to it, not a new request.
    decision = engine.spoken_decision(body.message)
    waiting = (
        db.query(AgentRun).filter_by(user_id=user_id, conversation_id=conversation_id, status="waiting").first()
        if decision is not None
        else None
    )
    if waiting is not None:
        proposed = db.query(AgentAction.id).filter_by(run_id=waiting.id, status="proposed").all()
        events = run.resume(waiting.id, {row.id: bool(decision) for row in proposed}, said=body.message)
    else:
        events = run.start(body.message, body.focus.model_dump() if body.focus else None)
    return EventStream(events)


@router.post("/runs/{run_id}/decide")
@limiter.limit("40/minute")
async def decide(
    request: Request,
    run_id: str,
    body: DecisionBody,
    db: Session = Depends(get_db),
    user_id: int = Depends(get_current_user_id),
    service: ProviderService = Depends(get_provider_service),
):
    """Answer a run's approval request; whatever is not approved is declined."""
    row = db.query(AgentRun).filter_by(id=run_id, user_id=user_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Request not found")
    if row.status != "waiting":
        raise HTTPException(status_code=409, detail="That request is no longer waiting for an answer.")
    _refuse_if_busy(row.conversation_id)
    run = engine.Run(user_id, row.conversation_id, service)
    return EventStream(run.resume(run_id, dict.fromkeys(body.approve, True)))


@router.get("/conversations")
def list_conversations(db: Session = Depends(get_db), user_id: int = Depends(get_current_user_id)):
    counts = dict(
        db.query(ChatHistory.conversation_id, func.count(ChatHistory.id))
        .filter(ChatHistory.user_id == user_id)
        .group_by(ChatHistory.conversation_id)
    )
    rows = db.query(Conversation).filter_by(user_id=user_id).order_by(Conversation.updated_at.desc()).limit(200)
    return [
        {"id": row.id, "title": row.title, "updated_at": row.updated_at.isoformat(), "messages": counts.get(row.id, 0)}
        for row in rows
    ]


@router.get("/conversations/{conversation_id}")
def read_conversation(
    conversation_id: int, db: Session = Depends(get_db), user_id: int = Depends(get_current_user_id)
):
    conversation = _owned(db, user_id, conversation_id)
    rows = (
        db.query(ChatHistory)
        .filter_by(user_id=user_id, conversation_id=conversation_id)
        .order_by(ChatHistory.id.desc())
        .limit(200)
        .all()
    )
    actions = {
        action.id: engine.action_view(action)
        for action in db.query(AgentAction)
        .join(AgentRun, AgentRun.id == AgentAction.run_id)
        .filter(AgentRun.conversation_id == conversation_id, AgentAction.user_id == user_id)
    }
    waiting = db.query(AgentRun.id).filter_by(user_id=user_id, conversation_id=conversation_id, status="waiting").first()
    messages = []
    for row in reversed(rows):
        meta = row.meta_data or {}
        parts = [
            {"type": "action", "action": actions[part["id"]]} if part["type"] == "action" else part
            for part in meta.get("parts", [])
            if part["type"] != "action" or part["id"] in actions
        ] or [{"type": "text", "text": row.content}]
        messages.append(
            {
                "id": row.id, "role": row.role, "at": row.timestamp.isoformat(), "parts": parts,
                "state": meta.get("state", "done"), "model": meta.get("model"),
            }
        )
    return {
        "id": conversation.id, "title": conversation.title, "messages": messages,
        "waiting_run_id": waiting[0] if waiting else None, "busy": engine.is_busy(conversation_id),
    }


@router.patch("/conversations/{conversation_id}")
def rename_conversation(
    conversation_id: int,
    body: ConversationPatch,
    db: Session = Depends(get_db),
    user_id: int = Depends(get_current_user_id),
):
    row = _owned(db, user_id, conversation_id)
    row.title = body.title
    db.commit()
    return {"id": row.id, "title": row.title}


@router.delete("/conversations/{conversation_id}")
def delete_conversation(
    conversation_id: int, db: Session = Depends(get_db), user_id: int = Depends(get_current_user_id)
):
    row = _owned(db, user_id, conversation_id)
    _refuse_if_busy(conversation_id)
    # Changes the assistant made stay in the ledger; only the words go.
    runs = db.query(AgentRun.id).filter_by(user_id=user_id, conversation_id=conversation_id)
    db.query(AgentAction).filter(AgentAction.run_id.in_(runs), AgentAction.status == "proposed").update(
        {"status": "declined"}, synchronize_session=False
    )
    db.query(AgentAction).filter(AgentAction.run_id.in_(runs)).update({"run_id": None}, synchronize_session=False)
    db.query(ChatHistory).filter_by(user_id=user_id, conversation_id=conversation_id).delete(synchronize_session=False)
    db.delete(row)
    db.commit()
    return {"deleted": conversation_id}
