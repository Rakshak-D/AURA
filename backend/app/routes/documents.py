"""The library: add, read and remove documents."""

import asyncio
from pathlib import PurePath

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, UploadFile
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..auth import get_current_user_id
from ..config import config
from ..database import get_db
from ..models.sql_models import Document, DocumentChunk
from ..providers.service import ProviderService, get_provider_service
from ..services import library, ocr
from ..utils.security import sanitize_filename

router = APIRouter(tags=["library"])
MAX_TEXT = 5_000_000

_CONTENT_TYPES = {
    ".pdf": {"application/pdf", "application/octet-stream"},
    ".txt": {"text/plain", "application/octet-stream"},
    ".md": {"text/markdown", "text/x-markdown", "text/plain", "application/octet-stream"},
    ".docx": {
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/octet-stream",
    },
    **{suffix: {"image/png", "image/jpeg", "image/webp", "image/tiff", "application/octet-stream"} for suffix in ocr.IMAGE_TYPES},
}


def _validated_filename(raw_name: str | None) -> tuple[str, str]:
    if not raw_name or len(raw_name) > 255:
        raise HTTPException(status_code=400, detail="Invalid filename")
    normalized = raw_name.replace("\\", "/")
    if PurePath(normalized).name != normalized or normalized in {".", ".."}:
        raise HTTPException(status_code=400, detail="Invalid filename")
    filename = sanitize_filename(normalized, max_length=200)
    suffix = PurePath(filename).suffix.lower()
    if suffix not in _CONTENT_TYPES:
        raise HTTPException(status_code=415, detail="Aura reads PDF, Word (.docx), Markdown, text and picture files.")
    return filename, suffix


def _owned(db: Session, user_id: int, document_id: int) -> Document:
    row = db.query(Document).filter_by(id=document_id, user_id=user_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Document not found")
    return row


def _views(db: Session, user_id: int, document_id: int | None = None) -> list[dict[str, object]]:
    query = (
        db.query(
            Document.id, Document.filename, Document.file_type, Document.uploaded_at, Document.indexing_error.label("note"),
            func.length(Document.content).label("characters"),
            func.count(DocumentChunk.id).label("passages"),
            func.count(DocumentChunk.embedding_model_id).label("embedded"),
        )
        .outerjoin(DocumentChunk, DocumentChunk.document_id == Document.id)
        .filter(Document.user_id == user_id)
        .group_by(Document.id)
        .order_by(Document.uploaded_at.desc(), Document.id.desc())
    )
    if document_id is not None:
        query = query.filter(Document.id == document_id)
    return [
        {
            "id": row.id, "filename": row.filename, "file_type": row.file_type,
            "uploaded_at": row.uploaded_at.isoformat(), "characters": row.characters,
            "passages": row.passages, "embedded": row.embedded, "note": row.note,
        }
        for row in query
    ]


@router.get("/documents")
def list_documents(db: Session = Depends(get_db), user_id: int = Depends(get_current_user_id)):
    library.ensure_passages(db, user_id)
    return _views(db, user_id)


@router.post("/documents", status_code=201)
async def add_document(
    background: BackgroundTasks,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user_id: int = Depends(get_current_user_id),
    service: ProviderService = Depends(get_provider_service),
):
    filename, suffix = _validated_filename(file.filename)
    content_type = (file.content_type or "application/octet-stream").split(";", 1)[0].lower()
    if content_type not in _CONTENT_TYPES[suffix]:
        raise HTTPException(status_code=415, detail="The file's type does not match its name.")
    raw = await file.read(config.max_upload_size + 1)
    if len(raw) > config.max_upload_size:
        raise HTTPException(status_code=413, detail="That file is larger than 50 MB.")
    if db.query(Document.id).filter_by(user_id=user_id, filename=filename).first():
        raise HTTPException(status_code=409, detail=f"{filename} is already in the library.")
    try:
        content, note = await asyncio.to_thread(library.extract_text, raw, suffix)
    except library.UnreadableDocument as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    if len(content) > MAX_TEXT:
        raise HTTPException(status_code=413, detail="There is too much text in that file.")
    row = Document(user_id=user_id, filename=filename, content=content, file_type=content_type)
    db.add(row)
    db.flush()
    library.build_passages(db, row)
    row.indexing_error = note
    db.commit()
    # Searchable by keyword now; meaning-based search follows if a model is set.
    background.add_task(library.embed_missing, user_id, service)
    return _views(db, user_id, row.id)[0]


@router.get("/documents/{document_id}")
def read_document(document_id: int, db: Session = Depends(get_db), user_id: int = Depends(get_current_user_id)):
    _owned(db, user_id, document_id)
    library.ensure_passages(db, user_id)
    passages = db.query(DocumentChunk).filter_by(document_id=document_id).order_by(DocumentChunk.position)
    content = db.query(Document.content).filter_by(id=document_id).scalar()
    return {
        **_views(db, user_id, document_id)[0],
        "text": content[:400_000],
        "truncated": len(content) > 400_000,
        "sections": [{"position": p.position, "locator": p.locator, "text": p.text} for p in passages.limit(2000)],
    }


@router.delete("/documents/{document_id}")
def delete_document(document_id: int, db: Session = Depends(get_db), user_id: int = Depends(get_current_user_id)):
    row = _owned(db, user_id, document_id)
    db.delete(row)
    db.commit()
    return {"deleted": document_id}
