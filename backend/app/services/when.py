"""Turn everyday time phrases into exact local instants.

Small local models pick the right tool but get calendar arithmetic wrong, so
the assistant passes phrases through ("friday 3pm") and this module resolves
them. Quick capture uses the same code, which is why it works with no model.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_WD = {name: i for i, name in enumerate(WEEKDAYS)} | {
    "mon": 0, "tue": 1, "tues": 1, "wed": 2, "weds": 2, "thu": 3, "thur": 3, "thurs": 3,
    "fri": 4, "sat": 5, "sun": 6,
}
_MONTHS = {name.lower(): i for i, name in enumerate(calendar.month_name) if name} | {
    name.lower(): i for i, name in enumerate(calendar.month_abbr) if name
} | {"sept": 9}
_WD_RE = "|".join(sorted(_WD, key=len, reverse=True))
_MO_RE = "|".join(sorted(_MONTHS, key=len, reverse=True))
_NUM = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "a couple of": 2, "a few": 3, "half an": 0.5, "half a": 0.5,
}
_NUM_RE = r"\d+(?:\.\d+)?|" + "|".join(sorted(_NUM, key=len, reverse=True))
_DAYPARTS = {"morning": time(9), "afternoon": time(14), "evening": time(18), "night": time(20)}
_LEAD = r"(?:(?:due|by|on|at|before|until|for|this|starting|from)\s+)*"


@dataclass(frozen=True, slots=True)
class When:
    """A resolved phrase. ``at`` is midnight when only a day was given."""

    at: datetime
    has_time: bool
    repeat: str | None = None
    minutes: int | None = None
    spans: tuple[tuple[int, int], ...] = ()
    has_day: bool = True

    @property
    def day(self) -> date:
        return self.at.date()

    def deadline(self) -> datetime:
        """The instant by which something due "then" is late."""
        return self.at if self.has_time else end_of_day(self.at)


def end_of_day(value: datetime) -> datetime:
    return value.replace(hour=23, minute=59, second=0, microsecond=0)


def day_bounds(day: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """Local midnight to local midnight, correct across DST changes."""
    return (
        datetime.combine(day, time(), tzinfo=tz),
        datetime.combine(day + timedelta(days=1), time(), tzinfo=tz),
    )


def add_months(value: datetime, months: int) -> datetime:
    index = value.month - 1 + months
    year, month = value.year + index // 12, index % 12 + 1
    return value.replace(year=year, month=month, day=min(value.day, calendar.monthrange(year, month)[1]))


def next_occurrence(value: datetime, repeat: str, tz: ZoneInfo) -> datetime:
    """Advance a repeating instant, keeping the same wall-clock time."""
    local = value.astimezone(tz)
    if repeat == "daily":
        result = local + timedelta(days=1)
    elif repeat == "weekdays":
        result = local + timedelta(days=1)
        while result.weekday() > 4:
            result += timedelta(days=1)
    elif repeat == "weekly":
        result = local + timedelta(days=7)
    elif repeat == "monthly":
        result = add_months(local, 1)
    else:
        raise ValueError("unknown repeat rule")
    return result.astimezone(timezone.utc)


def _number(text: str) -> float:
    return _NUM[text] if text in _NUM else float(text)


class _Scan:
    """Consumes matches so one piece of text is never read two ways."""

    def __init__(self, text: str) -> None:
        self.text = text.lower()
        self.spans: list[tuple[int, int]] = []

    def take(self, pattern: str, *, where=None) -> re.Match | None:
        for match in re.finditer(pattern, self.text):
            if any(match.start() < end and match.end() > start for start, end in self.spans):
                continue
            if where is not None and not where(match):
                continue
            self.spans.append(match.span())
            return match
        return None


def _clock(hour: int, minute: int, meridiem: str | None, *, evening: bool = False) -> time | None:
    if minute > 59 or hour > 24:
        return None
    if meridiem:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if meridiem.startswith("p") else 0)
    elif evening and 1 <= hour < 12:
        hour += 12
    return time(hour % 24, minute)


def _bare_hour(hour: int, evening: bool) -> int:
    """"at 5" almost always means 17:00; "at 9" means 09:00."""
    if 1 <= hour <= 7 or (evening and hour < 12):
        return hour + 12
    return hour


def parse_when(text: str, now: datetime) -> When | None:
    """Resolve the first time expression in ``text`` relative to aware local ``now``."""
    if not text or now.tzinfo is None:
        return None
    s = _Scan(text)
    tz = now.tzinfo
    today = now.date()
    day: date | None = None
    clock: time | None = None
    exact: datetime | None = None
    repeat: str | None = None
    minutes: int | None = None

    iso = s.take(r"\b(\d{4})-(\d{2})-(\d{2})(?:[t ](\d{2}):(\d{2})(?::\d{2}(?:\.\d+)?)?\s?(z|[+-]\d{2}:?\d{2})?)?(?!\d)")
    if iso:
        try:
            day = date(int(iso[1]), int(iso[2]), int(iso[3]))
            if iso[4]:
                clock = time(int(iso[4]), int(iso[5]))
                if iso[6]:
                    raw = iso[0].replace(" ", "t", 1).replace(" ", "")
                    exact = datetime.fromisoformat(raw.upper()).astimezone(tz)
        except ValueError:
            return None

    # --- repetition ---------------------------------------------------------
    if s.take(r"\b(?:every|each) ?(?:week ?day|working day|workday)s?\b|\bon weekdays\b"):
        repeat = "weekdays"
    elif m := s.take(rf"\b(?:every|each) ({_WD_RE})s?\b"):
        repeat, day = "weekly", _next_weekday(today, _WD[m[1]], include_today=True)
    elif m := s.take(r"\b(?:every|each) (morning|afternoon|evening|night)\b"):
        repeat, clock = "daily", _DAYPARTS[m[1]]
    elif s.take(r"\b(?:every ?day|each day|daily)\b"):
        repeat = "daily"
    elif s.take(r"\b(?:every|each) week\b|\bweekly\b"):
        repeat = "weekly"
    elif s.take(r"\b(?:every|each) month\b|\bmonthly\b"):
        repeat = "monthly"

    # --- relative offsets ---------------------------------------------------
    unit = r"(minute|min|hour|hr|day|week|month)s?"
    if m := s.take(rf"\bin (?:about )?({_NUM_RE}) {unit}\b") or s.take(rf"\b({_NUM_RE}) {unit} from now\b"):
        amount, kind = _number(m[1]), m[2]
        if kind in ("minute", "min", "hour", "hr"):
            delta = timedelta(minutes=amount) if kind.startswith("min") else timedelta(hours=amount)
            # Arithmetic on an aware local value is wall-clock; go through UTC for DST.
            exact = (now.astimezone(timezone.utc) + delta).astimezone(tz).replace(second=0, microsecond=0)
        elif kind == "day":
            day = today + timedelta(days=int(amount))
        elif kind == "week":
            day = today + timedelta(weeks=amount)
        else:
            day = add_months(now, max(1, int(amount))).date()

    # --- named days ---------------------------------------------------------
    evening = False
    if day is None and exact is None:
        if s.take(rf"{_LEAD}\bday after tomorrow\b"):
            day = today + timedelta(days=2)
        elif s.take(rf"{_LEAD}\b(?:tomorrow|tmrw|tmr|tomorow|tommorow|tommorrow)\b"):
            day = today + timedelta(days=1)
        elif s.take(rf"{_LEAD}\btonight\b"):
            day, evening = today, True
        elif s.take(rf"{_LEAD}\b(?:today|end of (?:the )?day|eod)\b"):
            day = today
        elif s.take(r"\byesterday\b"):
            day = today - timedelta(days=1)
        elif s.take(rf"{_LEAD}\b(?:the )?end of (?:the )?week\b|\beow\b"):
            day = today + timedelta(days=(4 - today.weekday()) % 7)
        elif s.take(rf"{_LEAD}\b(?:the )?end of (?:the )?month\b|\beom\b"):
            day = today.replace(day=calendar.monthrange(today.year, today.month)[1])
        elif s.take(rf"{_LEAD}\b(?:the )?weekend\b"):
            day = today if today.weekday() >= 5 else today + timedelta(days=5 - today.weekday())
        elif m := s.take(rf"{_LEAD}\bnext ({_WD_RE})\b"):
            day = today + timedelta(days=7 - today.weekday() + _WD[m[1]])
        elif s.take(rf"{_LEAD}\bnext week\b"):
            day = today + timedelta(days=7 - today.weekday())
        elif s.take(rf"{_LEAD}\bnext month\b"):
            day = add_months(now.replace(day=1), 1).date()
        else:
            day = _calendar_date(s, today)
        if day is None:
            m = s.take(rf"{_LEAD}\b({_WD_RE})\b", where=_plausible_weekday)
            if m:
                include = bool(re.search(r"\bthis\s", m[0]))
                day = _next_weekday(today, _WD[m[1]], include_today=include)
                weekday_is_today = _WD[m[1]] == today.weekday()
            else:
                weekday_is_today = False
        else:
            weekday_is_today = False
    else:
        weekday_is_today = False

    # --- time of day --------------------------------------------------------
    part = s.take(r"\b(?:in the |this |at )?(morning|afternoon|evening|night)\b") if clock is None else None
    if part:
        evening = evening or part[1] in ("evening", "night")
    if clock is None and exact is None:
        t = r"(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?"
        rng = s.take(
            rf"\b(?:from |at |between )?{t}\s*(?:-|–|to|until|and)\s*{t}(?![\d/-])",
            where=lambda m: bool(m[3] or m[6] or (m[2] and m[5]) or m[0].startswith(("from", "between"))),
        )
        if rng:
            end = _clock(int(rng[4]), int(rng[5] or 0), rng[6])
            start = _clock(int(rng[1]), int(rng[2] or 0), rng[3] or rng[6])
            if start and end and not rng[3] and rng[6] and start >= end:
                start = _clock(int(rng[1]), int(rng[2] or 0), "am")
            if start and end and not (rng[3] or rng[6]) and int(rng[1]) <= 7 and not rng[2]:
                start, end = start.replace(hour=start.hour + 12), end.replace(hour=(end.hour + 12) % 24)
            if start and end:
                span = (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)
                clock, minutes = start, span if span > 0 else span + 1440
        elif m := s.take(r"(?:\b(?:at|by|before|from)\s+)?\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)(?![a-z])"):
            clock = _clock(int(m[1]), int(m[2] or 0), m[3])
        elif m := s.take(r"(?:\b(?:at|by|before|from)\s+)?\b([01]?\d|2[0-3]):([0-5]\d)\b"):
            clock = _clock(int(m[1]), int(m[2]), None, evening=evening)
        elif s.take(r"(?:\b(?:at|by|before)\s+)?\b(?:noon|midday)\b"):
            clock = time(12)
        elif s.take(r"(?:\b(?:at|by|before)\s+)?\bmidnight\b"):
            clock = time(23, 59)
        elif m := s.take(r"\bat (\d{1,2})(?: o'?clock)?\b(?!\s*(?:%|/|\d|[a-z]+ street))"):
            hour = int(m[1])
            clock = time(_bare_hour(hour, evening)) if hour < 24 else None
        elif m := s.take(r"\b(\d{1,2}) o'?clock\b", where=lambda m: int(m[1]) < 24):
            clock = time(_bare_hour(int(m[1]), evening))
        elif part:
            clock = _DAYPARTS[part[1]]
        elif evening:
            clock = _DAYPARTS["night"]

    if minutes is None:
        minutes = _duration(s)

    spans = tuple(sorted(s.spans))
    if exact is not None:
        return When(exact, True, repeat, minutes, spans)
    if day is None and clock is None:
        if repeat is None:
            return None
        day = today
    if day is None:
        candidate = datetime.combine(today, clock, tzinfo=tz)
        if candidate <= now:
            candidate = datetime.combine(today + timedelta(days=1), clock, tzinfo=tz)
        if repeat == "weekdays":
            while candidate.weekday() > 4:
                candidate += timedelta(days=1)
        return When(candidate, True, repeat, minutes, spans, has_day=False)
    if weekday_is_today and clock is not None and datetime.combine(today, clock, tzinfo=tz) > now:
        day = today
    if clock is None:
        return When(datetime.combine(day, time(), tzinfo=tz), False, repeat, minutes, spans)
    result = datetime.combine(day, clock, tzinfo=tz)
    if repeat == "weekly" and result <= now:
        result += timedelta(days=7)
    return When(result, True, repeat, minutes, spans)


_LATER = r"later|after|forwards?|back(?:wards?)?|out|delay\w*|postpon\w*"
_EARLIER = r"earlier|before|sooner|bring \w+ (?:\w+ )*forwards?|up"


def parse_shift(text: str, context: str = "") -> timedelta | None:
    """Read "an hour later" or "back by 30 minutes" as a move relative to where something is.

    ``context`` is the whole request, used when the phrase alone gives no
    direction. "Push it back" is later and "bring it forward" is earlier.
    """
    m = re.fullmatch(
        rf"\W*(?:to |by |push(?:ed)? |move[d]? |it |{_LATER}|{_EARLIER}|\s)*({_NUM_RE}) (minute|min|hour|hr|day|week)s?"
        rf"(?: (?:{_LATER}|{_EARLIER}|than (?:now|planned)))*\W*", text.strip(), re.I,
    )
    if not m:
        return None
    for source in (text, context):
        if re.search(r"\b(?:earlier|sooner|before)\b|\bbring\b.*\bforward", source, re.I):
            sign = -1
            break
        if re.search(rf"\b(?:{_LATER}|push)\b", source, re.I):
            sign = 1
            break
    else:
        return None
    unit = {"min": "minutes", "hou": "hours", "hr": "hours", "day": "days", "wee": "weeks"}[m[2].lower()[:3]]
    return sign * timedelta(**{unit: _number(m[1].lower())})


def shift_in(message: str) -> timedelta | None:
    """The one relative move a whole message asks for, if there is exactly one."""
    amount = rf"(?:{_NUM_RE}) (?:minute|min|hour|hr|day|week)s?"
    found = [
        m[1] or m[2]
        for m in re.finditer(
            rf"\b(?:by|back|forward|push \w+|delay \w+) ({amount})\b|\b({amount}) (?:{_LATER}|{_EARLIER})\b", message, re.I
        )
    ]
    return parse_shift(found[0], message) if len(found) == 1 else None


def ends_by(message: str, at: datetime) -> bool:
    """Whether the message names this time as a limit ("two hours before lunch") and not as a start."""
    for m in re.finditer(r"\bbefore\s+(?:my\s+|the\s+)?(?:(lunch|noon|midday)|(dinner|supper)|(\d{1,2})(?::([0-5]\d))?\s*(?:am|pm)?\b)", message, re.I):
        midday, evening, hour, minute = m.groups()
        if (midday and 11 <= at.hour <= 13) or (evening and 17 <= at.hour <= 20):
            return True
        if hour and int(hour) % 12 == at.hour % 12 and int(minute or 0) == at.minute:
            return True
    return False


def _plausible_weekday(match: re.Match) -> bool:
    """"sun", "sat" and "wed" are also words; require context for short forms."""
    word = match[1]
    if word not in ("sun", "sat", "wed", "mon"):
        return True
    before, after = match.string[: match.start(1)], match.string[match.end(1):]
    return bool(
        re.search(r"(?:due|by|on|before|until|this|next)\s+$", before)
        or re.match(r"\s*(?:$|[,.]|at\b|\d|morning|afternoon|evening|night)", after)
    ) and not re.search(r"\b(?:the|i|we|they|she|he)\s+$", before)


def _next_weekday(today: date, weekday: int, *, include_today: bool) -> date:
    ahead = (weekday - today.weekday()) % 7
    return today + timedelta(days=ahead if ahead or include_today else 7)


def _calendar_date(s: _Scan, today: date) -> date | None:
    suffix = r"(?:st|nd|rd|th)?"
    month = year = None
    number = 0
    if m := s.take(rf"{_LEAD}\b(?:the )?(\d{{1,2}}){suffix}(?: of)? ({_MO_RE})\b\.?(?:,? (\d{{4}}))?"):
        number, month, year = int(m[1]), _MONTHS[m[2]], m[3]
    elif m := s.take(rf"{_LEAD}\b({_MO_RE})\.? (\d{{1,2}}){suffix}\b(?!:)(?:,? (\d{{4}}))?"):
        number, month, year = int(m[2]), _MONTHS[m[1]], m[3]
    elif m := s.take(rf"{_LEAD}\b(\d{{1,2}})/(\d{{1,2}})(?:/(\d{{2,4}}))?\b"):
        number, month, year = int(m[1]), int(m[2]), m[3]
        if month > 12:
            number, month = month, number
    elif m := s.take(rf"{_LEAD}\bthe (\d{{1,2}})(?:st|nd|rd|th)\b"):
        number = int(m[1])
        for offset in range(0, 13):
            index = today.month - 1 + offset
            try:
                candidate = date(today.year + index // 12, index % 12 + 1, number)
            except ValueError:
                continue
            if candidate >= today:
                return candidate
        return None
    else:
        return None
    try:
        if year:
            full = int(year) + (2000 if len(year) == 2 else 0)
            return date(full, month, number)
        candidate = date(today.year, month, number)
        return candidate if candidate >= today else date(today.year + 1, month, number)
    except ValueError:
        return None


def _duration(s: _Scan) -> int | None:
    unit = r"(hours?|hrs?|h|minutes?|mins?|m)"
    m = s.take(rf"\b(?:for|takes?|about|~)\s*(?:about )?({_NUM_RE})\s?{unit}(?: and a half)?\b") or s.take(
        r"\b(\d+(?:\.\d+)?)\s?(hours?|hrs?|h|mins?|minutes?)\b"
    )
    if not m:
        return None
    amount = _number(m[1])
    total = amount * 60 if m[2].startswith("h") else amount
    if m[0].endswith("and a half"):
        total += 30 if m[2].startswith("h") else 0
    return int(total) if 1 <= total <= 1440 else None


def describe(value: datetime, now: datetime, *, has_time: bool = True) -> str:
    """A short, unambiguous phrase for a local instant."""
    local = value.astimezone(now.tzinfo)
    days = (local.date() - now.date()).days
    if days == 0:
        label = "today"
    elif days == 1:
        label = "tomorrow"
    elif days == -1:
        label = "yesterday"
    else:
        label = f"{local:%A} {local.day} {local:%B}"
        if local.year != now.year:
            label += f" {local.year}"
    return f"{label} at {local:%H:%M}" if has_time else label


# --- quick capture ----------------------------------------------------------

_EVENT_WORDS = re.compile(
    r"\b(meeting|meet|appointment|lunch|dinner|breakfast|coffee|interview|exam|flight|train|class|lecture|"
    r"party|wedding|dentist|doctor|concert|movie|call with|standup|webinar|viva)\b", re.I
)
_PRIORITY = re.compile(r"(?:^|\s)(!{1,3}|!(?:low|medium|high|urgent))(?=\s|$)", re.I)
_REMIND = re.compile(r"^\s*(?:please\s+)?(?:remind me|reminder)(?:\s+(?:to|about|that|of))?[:\s]+", re.I)


@dataclass(frozen=True, slots=True)
class Captured:
    kind: str  # task | event | reminder
    title: str
    when: When | None
    priority: str


def capture(text: str, now: datetime) -> Captured | None:
    """Read one line of plain language as a task, event or reminder."""
    text = " ".join((text or "").split())[:400]
    if not text:
        return None
    priority = "medium"
    if mark := _PRIORITY.search(text):
        token = mark[1].lower()
        priority = {"!": "high", "!!": "urgent", "!!!": "urgent"}.get(token, token.lstrip("!"))
        text = (text[: mark.start()] + " " + text[mark.end():]).strip()
    reminder = _REMIND.match(text)
    when = parse_when(text, now)
    title = text
    if when:
        pieces, cursor = [], 0
        for start, end in when.spans:
            pieces.append(text[cursor:start])
            cursor = end
        pieces.append(text[cursor:])
        title = " ".join(" ".join(pieces).split())
    title = _REMIND.sub("", title + " ") if reminder else title
    title = re.sub(r"^\s*(?:to|that|about)\s+", "", title, flags=re.I) if reminder else title
    title = re.sub(r"(?:\s+(?:by|on|at|due|before|until|from|for|in))+\s*$", "", title, flags=re.I)
    title = re.sub(r"^(?:add|create)(?: a| an)?(?: new)? (?:task|todo|to-do)(?: to)?[:\s]+", "", title, flags=re.I)
    title = title.strip(" ,;:-–.")
    if not title:
        return None
    title = title[0].upper() + title[1:]
    if reminder:
        kind = "reminder"
    elif when and when.has_time and (_EVENT_WORDS.search(title) or when.minutes and re.search(r"\d\s*(?:am|pm)?\s*(?:-|–|to)\s*\d", text)):
        kind = "event"
    else:
        kind = "task"
    return Captured(kind, title[:200], when, priority)
