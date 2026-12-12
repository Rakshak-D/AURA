"""What AURA has been asked to keep. Small, explicit, and always inspectable."""

from __future__ import annotations

import re

from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..models.sql_models import ChatHistory, Conversation, Memory

ALWAYS_SHARE = 40


def _words(value: str) -> set[str]:
    return {word for word in re.findall(r"\w+", value.lower()) if len(word) > 2}


def all_memories(db: Session, user_id: int) -> list[Memory]:
    return db.query(Memory).filter_by(user_id=user_id).order_by(Memory.updated_at.desc(), Memory.id.desc()).all()


def relevant(db: Session, user_id: int, message: str) -> list[Memory]:
    """Everything while the list is short; the best matches once it is not."""
    rows = all_memories(db, user_id)
    if len(rows) <= ALWAYS_SHARE:
        return rows
    wanted = _words(message)
    return sorted(rows, key=lambda row: len(wanted & _words(row.content)), reverse=True)[:ALWAYS_SHARE]


def similar(db: Session, user_id: int, content: str) -> Memory | None:
    """An existing memory saying nearly the same thing."""
    wanted = _words(content)
    for row in all_memories(db, user_id):
        have = _words(row.content)
        if wanted and have and len(wanted & have) / len(wanted | have) >= 0.8:
            return row
    return None


def search_conversations(
    db: Session, user_id: int, query: str, *, exclude: int | None = None, limit: int = 6
) -> list[dict[str, object]]:
    words = sorted(_words(query), key=len, reverse=True)[:6]
    if not words:
        return []
    rows = (
        db.query(ChatHistory, Conversation.title)
        .join(Conversation, Conversation.id == ChatHistory.conversation_id)
        .filter(
            ChatHistory.user_id == user_id,
            Conversation.user_id == user_id,
            or_(*(ChatHistory.content.ilike(f"%{word}%") for word in words)),
        )
    )
    if exclude is not None:
        rows = rows.filter(ChatHistory.conversation_id != exclude)
    scored = [
        (sum(word in row.content.lower() for word in words), row, title)
        for row, title in rows.order_by(ChatHistory.id.desc()).limit(200)
    ]
    scored.sort(key=lambda item: item[0], reverse=True)
    return [
        {
            "conversation_id": row.conversation_id,
            "conversation": title,
            "role": row.role,
            "text": row.content[:400],
            "at": row.timestamp,
        }
        for _, row, title in scored[:limit]
    ]
