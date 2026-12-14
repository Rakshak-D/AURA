"""Request bodies for the HTTP API. Unknown fields are refused."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..providers.contracts import ModelRole

Priority = Literal["low", "medium", "high", "urgent"]
Repeat = Literal["daily", "weekdays", "weekly", "monthly"]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def _valid_zone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("invalid timezone") from exc
    return value


class TaskFields(Body):
    description: str | None = Field(default=None, max_length=10_000)
    due_date: datetime | None = None
    due_all_day: bool | None = None
    # A phrase such as "friday 3pm"; takes precedence over due_date, "" clears it.
    due: str | None = Field(default=None, max_length=100)
    category: str | None = Field(default=None, max_length=50)
    duration_minutes: int | None = Field(default=None, ge=5, le=1440)
    tags: list[str] | None = Field(default=None, max_length=20)
    recurring: Literal["daily", "weekly", "monthly"] | None = None
    priority: Priority | None = None


class TaskCreate(TaskFields):
    title: str = Field(min_length=1, max_length=200)
    recurring_end_date: datetime | None = None


class TaskUpdate(TaskFields):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    completed: bool | None = None


class PlanBody(Body):
    """Set aside time. With neither start nor when, the first free slot is used."""

    start: datetime | None = None
    when: str | None = Field(default=None, max_length=100)
    minutes: int | None = Field(default=None, ge=5, le=720)
    clear: bool = False


class EventBody(Body):
    title: str = Field(min_length=1, max_length=200)
    start: datetime
    minutes: int = Field(default=60, ge=5, le=1440)
    location: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=10_000)


class RoutineBody(Body):
    title: str = Field(min_length=1, max_length=200)
    start_time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    minutes: int = Field(default=60, ge=5, le=1440)
    days: list[int] = Field(min_length=1, max_length=7)

    @field_validator("days")
    @classmethod
    def weekdays(cls, value: list[int]) -> list[int]:
        if any(day not in range(7) for day in value):
            raise ValueError("days are 0 (Monday) to 6 (Sunday)")
        return sorted(set(value))


class CaptureBody(Body):
    text: str = Field(min_length=1, max_length=400)
    kind: Literal["task", "event", "reminder"] | None = None


class WhenBody(Body):
    text: str = Field(min_length=1, max_length=100)


class ReminderCreate(Body):
    task_id: int | None = None
    message: str | None = Field(default=None, min_length=1, max_length=300)
    reminder_time: datetime
    timezone: str = "UTC"
    recurrence: Repeat | None = None

    @field_validator("reminder_time")
    @classmethod
    def require_aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("reminder_time must include a timezone offset")
        return value.astimezone(timezone.utc)

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        return _valid_zone(value)


class SnoozeBody(Body):
    minutes: int = Field(default=10, ge=1, le=10_080)


class Focus(Body):
    """What is open beside the conversation. Only resolves to the owner's records."""

    kind: Literal["day", "task", "document"]
    id: int | None = None
    date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class ChatMessage(Body):
    message: str = Field(min_length=1, max_length=8000)
    conversation_id: int | None = None
    focus: Focus | None = None


class DecisionBody(Body):
    approve: list[int] = Field(default_factory=list, max_length=50)


class ConversationPatch(Body):
    title: str = Field(min_length=1, max_length=120)


class MemoryBody(Body):
    content: str = Field(min_length=3, max_length=500)


class UseLocalBody(Body):
    chat_model: str = Field(min_length=1, max_length=512)
    embedding_model: str | None = Field(default=None, max_length=512)


class SettingsUpdate(Body):
    username: str | None = Field(default=None, min_length=1, max_length=100)
    theme: Literal["graphite", "daybreak", "system"] | None = None
    timezone: str | None = Field(default=None, max_length=64)
    day_start: str | None = None
    day_end: str | None = None
    default_reminder_time: str | None = None
    notifications_enabled: bool | None = None
    desktop_notifications: bool | None = None
    ai_temperature: float | None = Field(default=None, ge=0, le=1.5)
    assistant_notes: str | None = Field(default=None, max_length=1200)
    ask_first: bool | None = None

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str | None) -> str | None:
        return None if value is None else _valid_zone(value)

    @field_validator("day_start", "day_end", "default_reminder_time")
    @classmethod
    def validate_clock(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
            raise ValueError("use 24-hour time such as 09:00")
        return value


class ModelRoleSelectionValue(BaseModel):
    """Validated persisted binding to one exact connection and model."""

    role: ModelRole
    connection_id: str
    model_id: str

    @field_validator("connection_id", "model_id")
    @classmethod
    def require_nonempty_identifier(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("connection_id and model_id must be non-empty")
        return value
