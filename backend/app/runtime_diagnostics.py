"""Readiness of what AURA itself needs. Models are optional and reported in Settings."""

import logging
import os
from typing import Any

from sqlalchemy import text

from . import database
from .config import config

logger = logging.getLogger(__name__)


def database_status() -> dict[str, Any]:
    try:
        schema = database.schema_status()
        if not schema["ready"]:
            return {"state": "schema_incomplete", "schema_version": schema["version"], "missing": schema["missing"]}
        with database.SessionLocal() as session:
            session.execute(text("SELECT 1"))
    except Exception:
        logger.exception("Database readiness check failed")
        return {"state": "unavailable", "schema_version": None, "missing": ["database"]}
    return {"state": "ready", "schema_version": schema["version"]}


def runtime_directories_status() -> dict[str, Any]:
    paths = {"data": config.data_dir, "uploads": config.uploads_dir, "logs": config.logs_dir}
    missing = [name for name, path in paths.items() if not path.is_dir() or not os.access(path, os.W_OK)]
    return {"state": "unavailable" if missing else "ready", "missing": missing}


def scheduler_status() -> dict[str, Any]:
    from .services import reminder_service

    scheduler = reminder_service.scheduler
    tick = reminder_service.last_scheduler_tick
    if scheduler is None:
        state = "not_initialized"
    else:
        state = "running" if scheduler.running else "stopped"
    return {"state": state, "last_tick": tick.isoformat() if tick else None}


def readiness_status() -> dict[str, Any]:
    core = {"database": database_status(), "directories": runtime_directories_status()}
    ready = all(part["state"] == "ready" for part in core.values())
    return {"status": "ready" if ready else "unavailable", "core": core, "reminders": scheduler_status()}


def startup_summary() -> dict[str, str]:
    return {"database": database_status()["state"], "reminders": scheduler_status()["state"]}
