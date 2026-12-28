"""Reads what people type into a form or after a command: days, times and lengths.

This is for short, exact answers. Whole sentences go to the models.
"""

from __future__ import annotations

import re
from datetime import date, time, timedelta

from .calendar import Problem
from .model import LEVELS

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
FULL_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
FULL_MONTHS = (
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
)


class Unclear(Problem):
    """This doesn't read as what was asked for."""


def read_time(text: str) -> time:
    """6pm, 6:30 pm, 18:30, noon or midnight. A bare 6 could mean either, so it isn't taken."""
    plain = text.strip().lower().replace(".", "")
    if plain in ("noon", "midnight"):
        return time(12 if plain == "noon" else 0)
    match = re.fullmatch(r"(\d{1,2})(?::(\d\d))?\s*(am|pm)?", plain)
    if not match or not (match[2] or match[3]):
        raise Unclear(f"“{text}” isn't a clear time. Try 6pm or 18:30.")
    hour, minute = int(match[1]), int(match[2] or 0)
    if match[3]:
        if not 1 <= hour <= 12:
            raise Unclear(f"“{text}” isn't a time.")
        hour = hour % 12 + 12 * (match[3] == "pm")
    if hour > 23 or minute > 59:
        raise Unclear(f"“{text}” isn't a time.")
    return time(hour, minute)


def read_length(text: str) -> int:
    """Minutes, from 90, 90m, 2h, 1.5h, 1h30 or 1h 30m."""
    plain = text.strip().lower()
    hour, minute = r"h(?:ours?|rs?)?", r"m(?:in(?:ute)?s?)?"
    minutes = None
    if match := re.fullmatch(rf"(\d+)\s*(?:{minute})?", plain):
        minutes = int(match[1])
    elif match := re.fullmatch(rf"(\d+)\s*{hour}\s*(\d+)\s*(?:{minute})?", plain):
        minutes = int(match[1]) * 60 + int(match[2])
    elif match := re.fullmatch(rf"(\d+(?:\.\d+)?)\s*{hour}", plain):
        minutes = round(float(match[1]) * 60)
    if not minutes:
        raise Unclear(f"“{text}” isn't a clear length. Try 45m, 2h or 1h30.")
    return minutes


def read_day(text: str, today: date) -> date:
    """today, tomorrow, fri, 4 jan, jan 4 2027 or 2027-01-04. Without a year, it's the next one."""
    plain = re.sub(r"[\s,]+", " ", text.strip().lower())
    if plain in ("today", "tonight"):
        return today
    if plain in ("tomorrow", "tmr", "tmrw"):
        return today + timedelta(days=1)
    if (weekday := _weekday(plain)) is not None:
        return today + timedelta(days=(weekday - today.weekday()) % 7)
    if re.fullmatch(r"\d{4}-\d\d-\d\d", plain):
        try:
            return date.fromisoformat(plain)
        except ValueError:
            raise Unclear(f"There's no {text}.") from None
    ordinal = r"(\d{1,2})(?:st|nd|rd|th)?"
    match = re.fullmatch(rf"{ordinal} ([a-z]+)(?: (\d{{4}}))?", plain)
    day, month, year = match.groups() if match else (None, None, None)
    if not match and (match := re.fullmatch(rf"([a-z]+) {ordinal}(?: (\d{{4}}))?", plain)):
        month, day, year = match.groups()
    names = [*FULL_MONTHS, *MONTHS, "sept"]
    if not match or month not in names:
        raise Unclear(f"“{text}” isn't a clear day. Try tomorrow, fri or 4 jan.")
    number = MONTHS.index(month[:3]) + 1
    # Far enough to reach the next 29 February.
    for candidate in [int(year)] if year else range(today.year, today.year + 9):
        try:
            found = date(candidate, number, int(day))
        except ValueError:
            continue
        if year or found >= today:
            return found
    raise Unclear(f"There's no {text}.")


def _weekday(word: str) -> int | None:
    if word in FULL_DAYS:
        return FULL_DAYS.index(word)
    return DAYS.index(word) if word in DAYS else {"tues": 1, "thur": 3, "thurs": 3}.get(word)


def read_when(text: str, today: date) -> tuple[date | None, time | None]:
    """A day, a time, or both in either order, such as "fri 6pm"."""
    words = [w for w in text.replace(",", " ").split() if w.lower() not in ("to", "at", "on")]
    if not words:
        raise Unclear("That needs a day or a time, such as fri 6pm.")
    for cut in range(len(words) + 1):
        one, two = " ".join(words[:cut]), " ".join(words[cut:])
        for day, moment in ((one, two), (two, one)):
            try:
                return (
                    read_day(day, today) if day else None,
                    read_time(moment) if moment else None,
                )
            except Unclear:
                continue
    raise Unclear(f"“{text}” isn't a clear time. Try fri 6pm, 18:30 or tomorrow.")


def read_days(text: str) -> list[int]:
    """The days of a repeat: day, weekdays, weekends, or mon,wed,fri."""
    plain = text.strip().lower()
    groups = {
        "day": range(7),
        "daily": range(7),
        "weekday": range(5),
        "weekdays": range(5),
        "weekend": (5, 6),
        "weekends": (5, 6),
    }
    if plain in groups:
        return list(groups[plain])
    found = {_weekday(word) for word in re.split(r"[\s,]+|\band\b", plain) if word}
    if not found or None in found:
        raise Unclear(f"“{text}” isn't clear. Try day, weekdays or mon,wed,fri.")
    return sorted(found)


def read_level(text: str) -> int:
    plain = text.strip().lower()
    for number, name in LEVELS.items():
        if plain in (name, name[0], str(number)) or (number == 2 and plain == "med"):
            return number
    raise Unclear(f"“{text}” should be low, medium or high.")
