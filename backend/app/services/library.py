"""Documents: extraction, passages and hybrid search inside SQLite.

Keyword search (FTS5) always works. When an embedding model is chosen, passages
also get vectors and both rankings are fused. No separate vector database.
"""

from __future__ import annotations

import logging
import re
from io import BytesIO

import numpy as np
from sqlalchemy import text
from sqlalchemy.orm import Session

from .. import database
from ..models.sql_models import Document, DocumentChunk
from ..providers.contracts import ModelRole
from ..providers.errors import ProviderError
from . import ocr

logger = logging.getLogger(__name__)
CHUNK_CHARS = 900
OVERLAP_CHARS = 140
MIN_SIMILARITY = 0.25
_PAGE = re.compile(r"^--- Page (\d+) ---$", re.M)
_HEADING = re.compile(r"^#{1,4}\s+(.{1,100})$", re.M)
_STOP = frozenset(
    "a about an and any are as at be by can did do does for from had has have how i if in is it its me my of on or "
    "our say says so that the their them there they this to was we were what when where which who why will with you "
    "your document file notes please tell find show".split()
)
# Too common to suggest that a question is about a particular document.
_COMMON = frozenset(
    "after all also back because been before being best could day days down even every first get give going good great "
    "happen happens hello help here into just know last like long look made make many may maybe more most much need new "
    "next not now old one only other out over really same sentence should some still take than thank thanks then these "
    "thing things think time today tomorrow two up use used using very want way week well were word words work would "
    "year years yes yet".split()
)


class UnreadableDocument(ValueError):
    """The file could not be turned into text; the message is safe to show."""


INSTALL_OCR = "To read pictures of text, install Tesseract, which is free, and start Aura again."


def extract_text(raw: bytes, suffix: str) -> tuple[str, str | None]:
    """The document's text and anything the person should know about it, or raise with a reason."""
    note = None
    if suffix in (".txt", ".md"):
        content = _decode(raw)
    elif suffix == ".pdf":
        content, note = _pdf_text(raw)
    elif suffix == ".docx":
        content = _docx_text(raw)
    elif suffix in ocr.IMAGE_TYPES:
        content, note = _image_text(raw), _FROM_PICTURE
    else:
        raise UnreadableDocument("That file type is not supported.")
    content = content.replace("\x00", "").replace("\r\n", "\n").strip()
    if not content:
        raise UnreadableDocument("This file has no text in it.")
    return content, note


_FROM_PICTURE = "Read from a picture, so some words may be wrong."


def _image_text(raw: bytes) -> str:
    if not ocr.available():
        raise UnreadableDocument(f"This is a picture. {INSTALL_OCR}")
    try:
        content = ocr.read_image(raw)
    except ocr.OcrFailed:
        raise UnreadableDocument("This picture could not be read. It may be damaged.") from None
    if not content:
        raise UnreadableDocument("No text was found in this picture.")
    return content


def _decode(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def _numbers(pages: list[int]) -> str:
    """Page numbers as people write them: 2, 4-6."""
    runs: list[list[int]] = []
    for page in pages:
        if runs and page == runs[-1][-1] + 1:
            runs[-1].append(page)
        else:
            runs.append([page])
    return ", ".join(str(run[0]) if len(run) == 1 else f"{run[0]}-{run[-1]}" for run in runs)


def _pdf_text(raw: bytes) -> tuple[str, str | None]:
    from pypdf import PdfReader

    try:
        reader = PdfReader(BytesIO(raw))
        if reader.is_encrypted and not reader.decrypt(""):
            raise UnreadableDocument("This PDF is password protected.")
        pages = [(number, (page.extract_text() or "").strip()) for number, page in enumerate(reader.pages, 1)]
    except UnreadableDocument:
        raise
    except Exception as exc:  # malformed PDFs raise from many layers of the parser
        raise UnreadableDocument("This PDF could not be read. It may be damaged.") from exc
    blank = [number for number, body in pages if not body]
    note = None
    if blank and ocr.available():
        try:
            found = ocr.read_pdf_pages(raw, blank[: ocr.MOST_PAGES])
        except Exception:  # PDFium can refuse a file that pypdf could open
            logger.warning("Scanned pages could not be drawn")
            found = {}
        read = [number for number in blank if found.get(number)]
        pages = [(number, body or found.get(number, "")) for number, body in pages]
        blank = [number for number in blank if number not in read]
        if read:
            which = "This" if len(read) == len(pages) else f"Page{'s' if len(read) > 1 else ''} {_numbers(read)}"
            note = f"{which} {'was' if len(read) in (1, len(pages)) else 'were'} read from pictures, so some words may be wrong."
    if not any(body for _, body in pages):
        raise UnreadableDocument(
            "No text was found in this PDF." if ocr.available() else f"This PDF is a scan, so it has no text in it. {INSTALL_OCR}"
        )
    if blank:
        missed = f"Page{'s' if len(blank) > 1 else ''} {_numbers(blank)} had no text that could be read."
        note = f"{note} {missed}" if note else missed if ocr.available() else f"{missed} {INSTALL_OCR}"
    return "\n\n".join(f"--- Page {number} ---\n{body}" for number, body in pages if body), note


def _docx_text(raw: bytes) -> str:
    from docx import Document as Docx

    try:
        parsed = Docx(BytesIO(raw))
    except Exception as exc:  # python-docx surfaces zip, XML and key errors
        raise UnreadableDocument("This Word file could not be read. It may be damaged.") from exc
    lines = []
    for paragraph in parsed.paragraphs:
        style = (paragraph.style.name or "") if paragraph.style else ""
        level = re.fullmatch(r"Heading ([1-4])", style)
        lines.append(("#" * int(level[1]) + " " if level else "") + paragraph.text)
    for table in parsed.tables:
        lines.extend(" | ".join(cell.text.strip() for cell in row.cells) for row in table.rows)
    return "\n".join(lines)


def _sections(content: str) -> list[tuple[str | None, str]]:
    marks = list(_PAGE.finditer(content))
    if marks:
        stops = [mark.start() for mark in marks[1:]] + [len(content)]
        return [(f"page {mark[1]}", content[mark.end() : stop]) for mark, stop in zip(marks, stops)]
    heads = list(_HEADING.finditer(content))
    if not heads:
        return [(None, content)]
    stops = [head.start() for head in heads[1:]] + [len(content)]
    return [(None, content[: heads[0].start()])] + [
        (head[1].strip(), content[head.start() : stop]) for head, stop in zip(heads, stops)
    ]


def _cut_point(window: str) -> int:
    """Prefer a paragraph, then a sentence, then a word boundary."""
    floor = CHUNK_CHARS // 3
    paragraph = window.rfind("\n\n")
    if paragraph > floor:
        return paragraph
    sentences = [match.end() for match in re.finditer(r"[.!?]\s", window)]
    if sentences and sentences[-1] > floor:
        return sentences[-1]
    for boundary in ("\n", " "):
        if (position := window.rfind(boundary)) > floor:
            return position
    return len(window)


def split_passages(content: str) -> list[tuple[str | None, str]]:
    """Split on natural boundaries, labelling each passage with its page or heading."""
    passages = []
    for label, body in _sections(content):
        body = re.sub(r"[ \t]+", " ", body).strip()
        start = 0
        while start < len(body):
            if len(body) - start <= CHUNK_CHARS:
                passages.append((label, body[start:].strip()))
                break
            cut = start + _cut_point(body[start : start + CHUNK_CHARS])
            passages.append((label, body[start:cut].strip()))
            # Step back a little, to a word start, so a fact split by the cut is still whole once.
            space = body.find(" ", cut - OVERLAP_CHARS, cut)
            start = space + 1 if space > start else cut
    return [(label, passage) for label, passage in passages if passage]


def build_passages(db: Session, document: Document) -> int:
    """(Re)create searchable passages. Keyword search is ready when this returns."""
    db.query(DocumentChunk).filter_by(document_id=document.id).delete(synchronize_session=False)
    passages = split_passages(document.content)
    db.add_all(
        DocumentChunk(
            document_id=document.id, user_id=document.user_id, position=index, locator=label, text=body
        )
        for index, (label, body) in enumerate(passages)
    )
    document.indexing_state = "indexed"
    document.indexing_error = None
    db.flush()
    return len(passages)


def ensure_passages(db: Session, user_id: int) -> None:
    """Documents from earlier versions have text but no passages yet."""
    have = db.query(DocumentChunk.document_id).filter_by(user_id=user_id).distinct()
    missing = db.query(Document).filter(Document.user_id == user_id, Document.id.not_in(have)).all()
    for document in missing:
        build_passages(db, document)
    if missing:
        db.commit()


def _prefixed(model_id: str, value: str, *, query: bool) -> str:
    """These model families are trained with task prefixes and rank poorly without."""
    if "nomic-embed" in model_id:
        return f"{'search_query' if query else 'search_document'}: {value}"
    if "embeddinggemma" in model_id:
        return f"task: search result | query: {value}" if query else f"title: none | text: {value}"
    return value


async def _embed(resolved, value: str, *, query: bool) -> np.ndarray:
    vector = await resolved["adapter"].embed(
        resolved["context"], resolved["model_id"], _prefixed(resolved["model_id"], value, query=query)
    )
    array = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(array))
    return array / norm if norm else array


def _embedding_role(db: Session, user_id: int, provider_service):
    if provider_service is None:
        return None
    try:
        return provider_service.resolve_role(db, user_id, ModelRole.EMBEDDING)
    except (ProviderError, LookupError):
        return None


async def embed_missing(user_id: int, provider_service) -> int:
    """Add vectors to passages that lack one for the current embedding model."""
    with database.SessionLocal() as db:
        ensure_passages(db, user_id)
        resolved = _embedding_role(db, user_id, provider_service)
        if resolved is None:
            return 0
        model_id = resolved["model_id"]
        pending = [
            (row.id, row.text)
            for row in db.query(DocumentChunk.id, DocumentChunk.text).filter(
                DocumentChunk.user_id == user_id,
                DocumentChunk.embedding_model_id.is_distinct_from(model_id),
            )
        ]
    done = 0
    for chunk_id, body in pending:
        try:
            vector = await _embed(resolved, body, query=False)
        except ProviderError as error:
            logger.warning("Passage embedding stopped: %s", error.code.value)
            break
        with database.session_scope(database.SessionLocal) as db:
            done += (
                db.query(DocumentChunk)
                .filter_by(id=chunk_id)
                .update({"embedding": vector.tobytes(), "embedding_model_id": model_id}, synchronize_session=False)
            )
    return done


def keyword_ranking(
    db: Session, user_id: int, query: str, limit: int, document_id: int | None = None
) -> list[int]:
    words = re.findall(r"\w+", query.lower())
    terms = ([word for word in words if word not in _STOP and len(word) > 1] or words)[:24]
    if not terms:
        return []
    # Quoted terms are literals to FTS5, so a query can never be parsed as syntax.
    rows = db.execute(
        text(
            "SELECT c.id FROM document_chunks_fts f JOIN document_chunks c ON c.id = f.rowid "
            "WHERE document_chunks_fts MATCH :q AND c.user_id = :u AND (:d IS NULL OR c.document_id = :d) "
            "ORDER BY bm25(document_chunks_fts) LIMIT :n"
        ),
        {"q": " OR ".join(f'"{term}"' for term in terms), "u": user_id, "d": document_id, "n": limit},
    )
    return [row[0] for row in rows]


def documents_about(db: Session, user_id: int, message: str) -> list[str]:
    """Names of documents that contain most of the meaningful words of a message."""
    words = dict.fromkeys(w for w in re.findall(r"\w+", message.lower()) if w not in _STOP | _COMMON and len(w) > 2)
    shared: dict[str, int] = {}
    for word in list(words)[:24]:
        for (name,) in db.execute(
            text(
                "SELECT DISTINCT d.filename FROM document_chunks_fts f JOIN document_chunks c ON c.id = f.rowid "
                "JOIN documents d ON d.id = c.document_id WHERE document_chunks_fts MATCH :q AND c.user_id = :u"
            ),
            {"q": f'"{word}"', "u": user_id},
        ):
            shared[name] = shared.get(name, 0) + 1
    needed = max(2, len(words) / 2)
    return [name for name, count in sorted(shared.items(), key=lambda item: -item[1]) if count >= needed][:3]


async def vector_ranking(
    db: Session, user_id: int, query: str, resolved, limit: int, document_id: int | None = None
) -> list[int]:
    stored = db.query(DocumentChunk.id, DocumentChunk.embedding).filter(
        DocumentChunk.user_id == user_id, DocumentChunk.embedding_model_id == resolved["model_id"]
    )
    if document_id is not None:
        stored = stored.filter(DocumentChunk.document_id == document_id)
    rows = stored.all()
    if not rows:
        return []
    needle = await _embed(resolved, query, query=True)
    matrix = np.frombuffer(b"".join(row[1] for row in rows), dtype=np.float32).reshape(len(rows), -1)
    similarity = matrix @ needle
    order = np.argsort(-similarity)[:limit]
    return [rows[int(index)][0] for index in order if similarity[index] >= MIN_SIMILARITY]


async def search(
    db: Session,
    user_id: int,
    query: str,
    provider_service=None,
    *,
    limit: int = 5,
    document_id: int | None = None,
) -> list[dict[str, object]]:
    """Best passages for a question, with where each came from."""
    query = query.strip()[:1000]
    if not query:
        return []
    ensure_passages(db, user_id)
    rankings = [keyword_ranking(db, user_id, query, 24, document_id)]
    resolved = _embedding_role(db, user_id, provider_service)
    if resolved is not None:
        try:
            rankings.append(await vector_ranking(db, user_id, query, resolved, 24, document_id))
        except (ProviderError, ValueError):
            logger.warning("Vector search unavailable; using keyword ranking only")
    # Reciprocal rank fusion: robust without calibrating two different score scales.
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, chunk_id in enumerate(ranking):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1 / (60 + rank)
    best = sorted(scores, key=scores.get, reverse=True)[:limit]
    found = {
        chunk.id: (chunk, filename)
        for chunk, filename in db.query(DocumentChunk, Document.filename)
        .join(Document, Document.id == DocumentChunk.document_id)
        .filter(DocumentChunk.id.in_(best), DocumentChunk.user_id == user_id)
    }
    return [
        {
            "document_id": found[i][0].document_id,
            "document": found[i][1],
            "locator": found[i][0].locator,
            "position": found[i][0].position,
            "text": found[i][0].text,
        }
        for i in best
        if i in found
    ]
