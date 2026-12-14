import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.middleware.gzip import GZipMiddleware

from .auth import authenticate_websocket
from .config import config
from .database import SessionLocal, init_db
from .agent.engine import recover_interrupted_runs
from .exposure import KnownHostMiddleware, announce
from .routes import (
    auth,
    chat,
    day,
    documents,
    export,
    health,
    ledger,
    memories,
    model_settings,
    reminders,
    search,
    settings,
    tasks,
)
from .runtime_diagnostics import startup_summary
from .services.reminder_service import (
    recover_stale_reminders,
    start_scheduler,
    stop_scheduler,
)
from .websocket_manager import manager

WEBSOCKET_PROTOCOL_VERSION = 1


def _ws_envelope(message_type: str, data: dict | None = None) -> dict:
    return {
        "protocol_version": WEBSOCKET_PROTOCOL_VERSION,
        "type": message_type,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "data": data or {},
    }


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    config.init_dirs()
    config.setup_logging()
    init_db()
    recover_interrupted_runs()
    with SessionLocal() as db:
        announce(db)
    if config.environment != "test" and config.reminder_scheduler_enabled:
        try:
            recover_stale_reminders()
            start_scheduler()
        except RuntimeError:
            logging.getLogger(__name__).warning(
                "Reminder scheduler unavailable; persistent reminders remain in SQLite"
            )
    logging.getLogger(__name__).info("Serving static files from %s", config.frontend_dir)
    logging.getLogger(__name__).info("Capability summary: %s", startup_summary())
    manager.set_loop(asyncio.get_running_loop())

    try:
        yield
    finally:
        stop_scheduler()
        await manager.shutdown()


app = FastAPI(title="AURA API", version="2.0.0", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    # Dictation is optional and uses the browser's own recogniser.
    "Permissions-Policy": "camera=(), microphone=(self), geolocation=()",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'self'; "
        "frame-ancestors 'none'; form-action 'self'"
    ),
}


class SecurityHeadersMiddleware:
    """Plain ASGI, so a client that disconnects mid-stream is noticed at once."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]

        async def send_with_headers(message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in _HEADERS.items():
                    headers.setdefault(name, value)
                if path.startswith("/api/"):
                    headers["Cache-Control"] = "no-store"
                elif path == "/" or path.startswith("/static/"):
                    # Always revalidate, so an update is never half old and half new.
                    headers["Cache-Control"] = "no-cache"
            await send(message)

        await self.app(scope, receive, send_with_headers)


app.add_middleware(SecurityHeadersMiddleware)

# Global Exception Handler
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logging.getLogger(__name__).exception("Unhandled application error")
    return JSONResponse(
        status_code=500,
        content={"message": "Internal Server Error"},
    )

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.cors_allowed_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Added last, so it looks at a request before anything else does.
app.add_middleware(KnownHostMiddleware)

for module in (
    auth, chat, tasks, day, reminders, documents, memories, ledger, search, export, settings, model_settings
):
    app.include_router(module.router, prefix="/api")
app.include_router(health.router)

# Static Files
# Compress browser assets only; API and streamed responses keep their existing semantics.
app.mount(
    "/static",
    GZipMiddleware(StaticFiles(directory=str(config.frontend_dir)), minimum_size=500),
    name="static",
)

# WebSocket
@app.websocket("/ws/notifications")
async def websocket_endpoint(websocket: WebSocket):
    db = SessionLocal()
    try:
        user = await authenticate_websocket(websocket, db)
        await manager.connect(websocket, user.id)
        await websocket.send_json(_ws_envelope(
            "ready",
            {"heartbeat_interval_seconds": config.websocket_heartbeat_interval_seconds},
        ))
    except Exception:
        manager.disconnect(websocket)
        db.close()
        return
    db.close()
    try:
        while True:
            try:
                raw_message = await asyncio.wait_for(
                    websocket.receive_text(),
                    timeout=config.websocket_heartbeat_interval_seconds * 2,
                )
            except asyncio.TimeoutError:
                await websocket.close(code=1001, reason="heartbeat timeout")
                break
            if len(raw_message.encode("utf-8")) > config.websocket_max_message_bytes:
                await websocket.send_json(_ws_envelope("error", {"code": "message_too_large"}))
                await websocket.close(code=1009, reason="message too large")
                break
            try:
                message = json.loads(raw_message)
            except json.JSONDecodeError:
                await websocket.send_json(_ws_envelope("error", {"code": "invalid_json"}))
                await websocket.close(code=1003, reason="invalid message")
                break
            if not isinstance(message, dict) or message.get("type") not in {"ping", "pong"}:
                await websocket.send_json(_ws_envelope("error", {"code": "unknown_message_type"}))
                await websocket.close(code=1003, reason="unsupported message")
                break
            if message["type"] == "ping":
                await websocket.send_json(_ws_envelope("pong"))
    except WebSocketDisconnect:
        pass
    except Exception:
        logging.getLogger(__name__).warning("WebSocket connection closed unexpectedly")
    finally:
        manager.disconnect(websocket)

@app.get("/")
async def root():
    return FileResponse(str(config.frontend_dir / "index.html"))
