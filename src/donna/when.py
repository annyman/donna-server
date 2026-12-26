"""Reads which days someone wants to see, for wordings clear enough to need no model."""

from __future__ import annotations

import re
from datetime import date, timedelta

MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
NUMBERS = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}

_AFTER_NEXT = re.compile(r"\bnext (to |to the )?next week\b|\bweek after (the )?next\b")
_WEEKS_AWAY = re.compile(
    rf"\bin (?P<a>\d\d?|{'|'.join(NUMBERS)}) weeks?\b"
    rf"|\b(?P<b>\d\d?|{'|'.join(NUMBERS)}) weeks? from (now|today)\b"
)
_MONTH = (
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_DAY = r"(\d\d?)(?:st|nd|rd|th)?"
_DATE = re.compile(rf"\b(?:{_DAY} (?:of )?{_MONTH}|{_MONTH} (?:the )?{_DAY})\b(?:,? (\d{{4}})\b)?")


def read_days(sentence: str, today: date) -> tuple[date, date] | None:
    """The first and last day asked for, or None if a model should read it."""
    text = re.sub(r"\s+", " ", sentence.lower())
    monday = today - timedelta(days=today.weekday())
    dates = list(_DATE.finditer(text))
    if not dates:
        weeks = None
        if _AFTER_NEXT.search(text):
            weeks = 2
        elif match := _WEEKS_AWAY.search(text):
            number = match["a"] or match["b"]
            weeks = NUMBERS.get(number) or int(number)
        if weeks is None:
            return None
        first = monday + timedelta(weeks=weeks)
        return first, first + timedelta(days=6)
    if len(dates) > 1:
        return None
    found = _read_date(dates[0], today)
    rest = text[: dates[0].start()] + text[dates[0].end() :]
    # "2 weeks from 4 jan" and "from 4 to 9 jan" say more than one date does.
    if not found or re.search(r"\d|\b(weeks|days|month|from|to|until|till|after|before)\b", rest):
        return None
    if re.search(r"\bweek\b", rest):
        first = found - timedelta(days=found.weekday())
        return first, first + timedelta(days=6)
    return found, found


def find_date(sentence: str, today: date) -> tuple[date, str] | None:
    """The one date a sentence names, such as "4th jan", with the words that name it."""
    found = list(_DATE.finditer(sentence.lower()))
    if len(found) != 1 or not (day := _read_date(found[0], today)):
        return None
    return day, found[0][0]


def names_today(sentence: str, today: date) -> bool:
    """Whether the sentence itself says today, so that the task must not overflow."""
    text = sentence.lower()
    if re.search(
        rf"\b(today|tonight|this (morning|afternoon|evening)|now|{today:%A})\b", text, re.I
    ):
        return True
    return any(_read_date(match, today) == today for match in _DATE.finditer(text))


def _read_date(match: re.Match, today: date) -> date | None:
    day = int(match[1] or match[4])
    month = MONTHS.index((match[2] or match[3])[:3]) + 1
    years = [int(match[5])] if match[5] else [today.year - 1, today.year, today.year + 1]
    found = []
    for year in years:
        try:
            found.append(date(year, month, day))
        except ValueError:
            continue
    # With no year given, the nearest one: in December, "4 jan" is next month.
    return min(found, key=lambda d: abs(d - today), default=None)
