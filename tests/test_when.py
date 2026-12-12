"""Date language: the arithmetic the model is never trusted with."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from backend.app.services.when import capture, next_occurrence, parse_when

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 12, 15, 40, tzinfo=IST)  # a Saturday


@pytest.mark.parametrize(
    ("phrase", "expected", "has_time"),
    [
        ("tomorrow at 9am", "2026-12-13 09:00", True),
        ("tomorrow", "2026-12-13 00:00", False),
        ("tonight", "2026-12-12 20:00", True),
        ("9 tonight at 9", "2026-12-12 21:00", True),
        ("friday 3pm", "2026-12-18 15:00", True),
        ("by Friday", "2026-12-18 00:00", False),
        ("next friday", "2026-12-18 00:00", False),
        ("next week", "2026-12-14 00:00", False),
        ("day after tomorrow 17:30", "2026-12-14 17:30", True),
        ("in 2 hours", "2026-12-12 17:40", True),
        ("in half an hour", "2026-12-12 16:10", True),
        ("in 3 days", "2026-12-15 00:00", False),
        ("at 5", "2026-12-12 17:00", True),
        ("at 9", "2026-12-13 09:00", True),
        ("2pm", "2026-12-13 14:00", True),
        ("dec 20", "2026-12-20 00:00", False),
        ("20th December at noon", "2026-12-20 12:00", True),
        ("3 jan", "2027-01-03 00:00", False),
        ("the 15th", "2026-12-15 00:00", False),
        ("the 5th", "2027-01-05 00:00", False),
        ("25/12", "2026-12-25 00:00", False),
        ("end of the month", "2026-12-31 00:00", False),
        ("tomorrow morning", "2026-12-13 09:00", True),
        ("thursday evening at 7", "2026-12-17 19:00", True),
        ("2026-12-14T10:30", "2026-12-14 10:30", True),
        ("2026-12-14T05:00:00Z", "2026-12-14 10:30", True),
        ("saturday at 6pm", "2026-12-12 18:00", True),
        ("saturday", "2026-12-19 00:00", False),
    ],
)
def test_phrases(phrase, expected, has_time):
    when = parse_when(phrase, NOW)
    assert when is not None
    assert (when.at.strftime("%Y-%m-%d %H:%M"), when.has_time) == (expected, has_time)


@pytest.mark.parametrize("phrase", ["", "buy milk", "the sun is out", "chapter 12", "I sat down", "version 2.5"])
def test_ordinary_text_is_not_a_time(phrase):
    assert parse_when(phrase, NOW) is None


def test_ranges_durations_and_repeats():
    when = parse_when("monday from 3 to 4:30pm", NOW)
    assert (when.at.hour, when.minutes) == (15, 90)
    assert parse_when("tomorrow 10am for 45 minutes", NOW).minutes == 45
    assert parse_when("11am-1pm tomorrow", NOW).minutes == 120
    every = parse_when("every weekday at 8am", NOW)
    assert (every.repeat, every.at.strftime("%a %H:%M")) == ("weekdays", "Mon 08:00")
    assert parse_when("every monday 6pm", NOW).repeat == "weekly"
    assert parse_when("every day at 9pm", NOW).at.day == 12


def test_repeats_keep_wall_clock_across_dst_and_month_ends():
    london = ZoneInfo("Europe/London")
    before = datetime(2026, 3, 28, 9, 0, tzinfo=london)
    assert next_occurrence(before, "daily", london).astimezone(london).hour == 9
    jan = datetime(2027, 1, 31, 9, 0, tzinfo=london)
    assert next_occurrence(jan, "monthly", london).astimezone(london).day == 28
    friday = datetime(2026, 12, 11, 9, 0, tzinfo=london)
    assert next_occurrence(friday, "weekdays", london).astimezone(london).strftime("%a") == "Mon"


@pytest.mark.parametrize(
    ("line", "kind", "title"),
    [
        ("Remind me to send the thesis draft to Prof. Rao tomorrow at 9am", "reminder", "Send the thesis draft to Prof. Rao"),
        ("remind me tomorrow at 5 to call mum", "reminder", "Call mum"),
        ("Lunch with Priya friday 1pm", "event", "Lunch with Priya"),
        ("Submit networks assignment by thursday !!", "task", "Submit networks assignment"),
        ("buy milk", "task", "Buy milk"),
        ("Read chapter 12", "task", "Read chapter 12"),
        ("Design review 3-4pm monday", "event", "Design review"),
    ],
)
def test_capture(line, kind, title):
    result = capture(line, NOW)
    assert (result.kind, result.title) == (kind, title)


def test_capture_reads_priority_and_duration():
    result = capture("Revise graphs tomorrow for 2 hours !high", NOW)
    assert (result.priority, result.when.minutes, result.title) == ("high", 120, "Revise graphs")
    assert capture("   ", NOW) is None
