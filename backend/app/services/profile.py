"""Per-person settings with one set of defaults, and the person's local clock."""

from __future__ import annotations

from datetime import datetime, time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..models.sql_models import User

DEFAULTS: dict[str, object] = {
    "theme": "graphite",
    "timezone": None,
    "day_start": "08:00",
    "day_end": "22:00",
    "default_reminder_time": "09:00",
    "notifications_enabled": True,
    "desktop_notifications": True,
    "ai_temperature": 0.4,
    "assistant_notes": "",
    "ask_first": False,
}
_THEMES = {"light": "daybreak", "dark": "graphite"}


def settings_for(user: User) -> dict[str, object]:
    stored = {k: v for k, v in (user.settings or {}).items() if k in DEFAULTS and v is not None}
    merged = {**DEFAULTS, **stored}
    merged["theme"] = _THEMES.get(str(merged["theme"]), merged["theme"])
    return merged


def zone_for(user: User) -> ZoneInfo:
    name = (user.settings or {}).get("timezone")
    try:
        return ZoneInfo(str(name)) if name else ZoneInfo("UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def local_now(user: User) -> datetime:
    return datetime.now(zone_for(user))


def clock_time(value: object, fallback: time) -> time:
    try:
        hour, minute = str(value).split(":", 1)
        return time(int(hour), int(minute))
    except (TypeError, ValueError):
        return fallback


def waking_hours(user: User) -> tuple[time, time]:
    values = settings_for(user)
    start = clock_time(values["day_start"], time(8))
    end = clock_time(values["day_end"], time(22))
    return (start, end) if start < end else (time(8), time(22))
