"""The day as one line of time: commitments, planned work, deadlines, reminders.

Everything here is computed from stored records, so the brief and the notices
are exact and available with no model.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..models.sql_models import Event, Reminder, RoutineEvent, Task, User
from .profile import clock_time, local_now, waking_hours, zone_for
from .tasks import open_tasks
from .when import day_bounds, describe

BUSY = {"event", "routine", "work"}


@dataclass(slots=True)
class Item:
    kind: str  # event | routine | work | deadline | reminder
    id: int
    title: str
    start: datetime
    end: datetime
    detail: str | None = None
    priority: str | None = None
    done: bool = False
    all_day: bool = False
    clashes: bool = False
    status: str | None = None

    @property
    def minutes(self) -> int:
        return int((self.end - self.start).total_seconds() // 60)

    def as_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "id": self.id,
            "title": self.title,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "detail": self.detail,
            "priority": self.priority,
            "done": self.done,
            "all_day": self.all_day,
            "clashes": self.clashes,
            "status": self.status,
        }


def repeat_days(event: RoutineEvent) -> set[int]:
    return {int(part) for part in event.days_of_week.split(",") if part.strip().isdigit()}


def items_for(db: Session, user: User, day: date) -> list[Item]:
    tz = zone_for(user)
    start, end = day_bounds(day, tz)
    items: list[Item] = []
    for row in db.query(Event).filter(Event.user_id == user.id, Event.start_at < end, Event.end_at > start):
        items.append(
            Item("event", row.id, row.title, row.start_at.astimezone(tz), row.end_at.astimezone(tz), row.location)
        )
    for row in db.query(RoutineEvent).filter(RoutineEvent.user_id == user.id):
        if day.weekday() in repeat_days(row):
            begins = datetime.combine(day, clock_time(row.start_time, time(9)), tzinfo=tz)
            items.append(
                Item("routine", row.id, row.title, begins, begins + timedelta(minutes=row.duration_minutes))
            )
    tasks = db.query(Task).filter(
        Task.user_id == user.id,
        or_(
            (Task.planned_start >= start) & (Task.planned_start < end),
            (Task.due_date >= start) & (Task.due_date < end),
        ),
    )
    for row in tasks:
        done = bool(row.completed)
        if row.planned_start and start <= row.planned_start < end:
            begins = row.planned_start.astimezone(tz)
            items.append(
                Item(
                    "work", row.id, row.title, begins, begins + timedelta(minutes=row.duration_minutes),
                    priority=row.priority, done=done,
                )
            )
        if row.due_date and start <= row.due_date < end:
            due = row.due_date.astimezone(tz)
            items.append(
                Item(
                    "deadline", row.id, row.title, due, due,
                    priority=row.priority, done=done, all_day=bool(row.due_all_day),
                )
            )
    for row in db.query(Reminder).filter(
        Reminder.user_id == user.id,
        Reminder.reminder_time >= start,
        Reminder.reminder_time < end,
        Reminder.status != "cancelled",
    ):
        at = row.reminder_time.astimezone(tz)
        title = row.message or (row.task.title if row.task else "Reminder")
        items.append(Item("reminder", row.id, title, at, at, done=row.status == "sent", status=row.status))
    items.sort(key=lambda item: (item.start, item.end))
    busy = [item for item in items if item.kind in BUSY and not item.done]
    for index, item in enumerate(busy):
        for other in busy[index + 1 :]:
            if other.start < item.end and other.end > item.start:
                item.clashes = other.clashes = True
    return items


def free_slots(
    items: list[Item], user: User, day: date, *, after: datetime | None = None, minimum: int = 15
) -> list[tuple[datetime, datetime]]:
    """Open stretches within waking hours."""
    tz = zone_for(user)
    opens, closes = waking_hours(user)
    need = timedelta(minutes=minimum)
    cursor = datetime.combine(day, opens, tzinfo=tz)
    limit = datetime.combine(day, closes, tzinfo=tz)
    if after is not None and after > cursor:
        # Offer 15:45 rather than 15:43.
        cursor = after.replace(minute=0, second=0, microsecond=0) + timedelta(
            minutes=(after.minute // 15 + 1) * 15
        )
    slots = []
    for item in items:
        if item.kind not in BUSY or item.done or item.end <= cursor:
            continue
        slots.append((cursor, min(item.start, limit)))
        cursor = max(cursor, item.end)
    slots.append((cursor, limit))
    return [(begins, ends) for begins, ends in slots if ends - begins >= need]


def find_slot(
    db: Session,
    user: User,
    minutes: int,
    *,
    first: date | None = None,
    before: datetime | None = None,
    horizon: int = 14,
) -> datetime | None:
    """The first opening long enough, from now (or ``first``) and before a deadline."""
    now = local_now(user)
    day = max(first or now.date(), now.date())
    for offset in range(horizon):
        current = day + timedelta(days=offset)
        if before is not None and day_bounds(current, now.tzinfo)[0] >= before:
            return None
        items = items_for(db, user, current)
        for begins, _ends in free_slots(items, user, current, after=now, minimum=minutes):
            if before is None or begins + timedelta(minutes=minutes) <= before:
                return begins
    return None


def overlapping(
    db: Session, user: User, start: datetime, end: datetime, *, ignore: tuple[str, int] | None = None
) -> list[Item]:
    day = start.astimezone(zone_for(user)).date()
    return [
        item
        for item in items_for(db, user, day)
        if item.kind in BUSY
        and not item.done
        and (item.kind, item.id) != ignore
        and item.start < end
        and item.end > start
    ]


def spoken(minutes: int) -> str:
    hours, rest = divmod(int(minutes), 60)
    if not hours:
        return f"{rest} minute{'' if rest == 1 else 's'}"
    if not rest:
        return "an hour" if hours == 1 else f"{hours} hours"
    return f"{hours} h {rest} min"


def count(number: int, noun: str) -> str:
    words = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
    return f"{words[number] if number < 10 else number} {noun}{'' if number == 1 else 's'}"


def _upper(value: str) -> str:
    return value[:1].upper() + value[1:]


def brief(user: User, day: date, items: list[Item]) -> str:
    """One to three plain sentences describing the day."""
    now = local_now(user)
    commitments = [i for i in items if i.kind in ("event", "routine")]
    due = [i for i in items if i.kind == "deadline" and not i.done]
    work = [i for i in items if i.kind == "work" and not i.done]
    if day < now.date():
        finished = len({i.id for i in items if i.kind in ("deadline", "work") and i.done})
        return f"{_upper(count(len(commitments), 'commitment'))}, {count(finished, 'task')} finished."
    sentences = []
    if day == now.date():
        current = next((i for i in commitments + work if i.start <= now < i.end), None)
        ahead = next((i for i in commitments if i.start > now), None)
        if current:
            sentences.append(f"{current.title} until {current.end:%H:%M}.")
        if ahead:
            gap = int((ahead.start - now).total_seconds() // 60)
            sentences.append(f"{ahead.title} at {ahead.start:%H:%M}, {'in ' + spoken(gap) if gap else 'any moment'}.")
        elif not current:
            sentences.append("Nothing else on the calendar today." if commitments else "Nothing on the calendar today.")
    elif commitments:
        first = commitments[0]
        sentences.append(
            f"{_upper(count(len(commitments), 'commitment'))}, starting with {first.title} at {first.start:%H:%M}."
        )
    else:
        sentences.append("Nothing on the calendar yet.")
    if due:
        sentences.append(f"{due[0].title} is due." if len(due) == 1 else f"{_upper(count(len(due), 'task'))} are due.")
    if work and not any(i.start <= now < i.end for i in work):
        sentences.append(f"{_upper(spoken(sum(i.minutes for i in work)))} of work planned.")
    return " ".join(sentences[:3])


def notices(db: Session, user: User) -> list[dict[str, object]]:
    """At most three things worth raising, each with an action that settles it."""
    now = local_now(user)
    result: list[dict[str, object]] = []
    open_rows = open_tasks(db, user.id)
    late = [task for task in open_rows if task.due_date and task.due_date < now]
    if late:
        first = late[0]
        when = describe(first.due_date, now, has_time=not first.due_all_day)
        text = (
            f"{first.title} was due {when}."
            if len(late) == 1
            else f"{_upper(count(len(late), 'task'))} are past due. The oldest is {first.title}, due {when}."
        )
        actions = [{"label": "Mark done", "op": "complete", "task_id": first.id}] if len(late) == 1 else [
            {"label": "Review", "op": "show_plan"}
        ]
        if not first.planned_start or first.planned_start < now:
            slot = find_slot(db, user, first.duration_minutes)
            if slot:
                actions.append(
                    {
                        "label": f"Make time {describe(slot, now)}",
                        "op": "plan",
                        "task_id": first.id,
                        "start": slot.isoformat(),
                    }
                )
        result.append({"id": f"late-{first.id}-{len(late)}", "tone": "late", "text": text, "actions": actions})
    for day in (now.date(), now.date() + timedelta(days=1)):
        clash = [item for item in items_for(db, user, day) if item.clashes and item.end > now]
        if len(clash) >= 2:
            a, b = clash[0], clash[1]
            result.append(
                {
                    "id": f"clash-{a.kind}{a.id}-{b.kind}{b.id}-{day}",
                    "tone": "clash",
                    "text": f"{a.title} and {b.title} overlap {describe(b.start, now)}.",
                    "actions": [{"label": "Show", "op": "show_day", "date": day.isoformat()}],
                }
            )
            break
    for task in open_rows:
        if (
            not task.due_date
            or not now < task.due_date <= now + timedelta(days=4)
            or (task.planned_start and task.planned_start >= now - timedelta(hours=12))
            or task.duration_minutes < 30
        ):
            continue
        slot = find_slot(db, user, task.duration_minutes, before=task.due_date)
        due = describe(task.due_date, now, has_time=not task.due_all_day)
        if slot is None:
            text = f"{task.title} is due {due}, and there is no free {spoken(task.duration_minutes)} before then."
            actions = [{"label": "Show", "op": "show_plan"}]
        else:
            text = f"{task.title} is due {due} with no time set aside."
            actions = [
                {
                    "label": f"Plan it {describe(slot, now)}",
                    "op": "plan",
                    "task_id": task.id,
                    "start": slot.isoformat(),
                }
            ]
        result.append({"id": f"unplanned-{task.id}", "tone": "soon", "text": text, "actions": actions})
        break
    return result[:3]


def coming_up(db: Session, user: User, day: date, *, days: int = 7, most: int = 5) -> list[dict[str, object]]:
    """The next things after ``day``, leaving out what happens every week anyway."""
    found = []
    for offset in range(1, days + 1):
        current = day + timedelta(days=offset)
        for item in items_for(db, user, current):
            # An event that runs past midnight is listed on the day it begins.
            if item.kind != "routine" and not item.done and item.start.date() == current and len(found) < most:
                found.append(item.as_dict())
        if len(found) == most:
            break
    return found


def week_load(db: Session, user: User, day: date) -> list[dict[str, object]]:
    """Busy minutes and deadline counts for seven days around ``day``.

    Weeks are counted from today, so what is shown first is what is still to come.
    """
    today = local_now(user).date()
    first = today + timedelta(days=(day - today).days // 7 * 7)
    result = []
    for offset in range(7):
        current = first + timedelta(days=offset)
        items = items_for(db, user, current)
        result.append(
            {
                "date": current.isoformat(),
                "busy_minutes": sum(i.minutes for i in items if i.kind in BUSY),
                "due": sum(1 for i in items if i.kind == "deadline" and not i.done),
            }
        )
    return result


def describe_day(db: Session, user: User, day: date) -> str:
    """Plain-text agenda for the assistant."""
    now = local_now(user)
    items = items_for(db, user, day)
    lines = []
    for item in items:
        done = ", done" if item.done else ""
        if item.kind == "deadline":
            when = "due" if item.all_day else f"due {item.start:%H:%M}"
            lines.append(f"- {when}: {item.title} (task #{item.id}{done})")
        elif item.kind == "reminder":
            lines.append(f"- {item.start:%H:%M} reminder: {item.title}")
        else:
            label = {"event": "event", "routine": "every week", "work": f"time set aside for task #{item.id}"}[item.kind]
            clash = ", overlaps another" if item.clashes else ""
            lines.append(f"- {item.start:%H:%M}-{item.end:%H:%M} {item.title} ({label}{done}{clash})")
    body = "\n".join(lines) if lines else "- nothing scheduled"
    text = f"{day:%A} {day.day} {day:%B}\n{body}"
    if day >= now.date():
        openings = free_slots(items, user, day, after=now, minimum=30)
        text += "\nFree: " + (", ".join(f"{a:%H:%M}-{b:%H:%M}" for a, b in openings) or "none")
    return text
