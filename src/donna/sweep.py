"""Reads requests to clear many things at once, like "clear everything after lunch tomorrow".

Clearing the wrong thing is worse than asking again, so every word has to make sense here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from .model import day_end, day_start
from .when import find_date, read_days

_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_PARTS = {"morning": (0, 12), "afternoon": (12, 17), "evening": (17, 24), "night": (17, 24)}
_THINGS = r"(?:tasks?|events?|plans?|things|stuff|blocks?|schedule|calendar|timetable)"
_DAY = rf"(?:today|tonight|tomorrow|(?:this |next |on )?(?:{'|'.join(_DAYS)})|this week|next week)"
_START = re.compile(
    r"(?:(?:ok|okay|hey|donna|please|just|can you|could you)[, ]+)*"
    r"(?:clear|cancel|remove|delete|wipe|drop|scrap)(?: out| off| up)? (?P<rest>.+)"
)
_WHAT = re.compile(
    rf"(?:everything(?: else)?|all (?:of )?(?:my |the )?{_THINGS}"
    r"|(?:the |my )?(?:whole |entire |rest of (?:the |my )?)?"
    rf"(?:day|{'|'.join(_PARTS)}|{_THINGS}))(?=\W|$)"
    rf"|(?=(?:{_DAY}|(?:the )?week)(?:\W|$))"
)
_TIME = r"(?:noon|midnight|\d{1,2}(?:[:.]\d\d)?\s*(?:[ap]\.?m\.?)?)"
_BETWEEN = re.compile(rf"\b(?:between|from) ({_TIME}) (?:and|to|till|until) ({_TIME})(?=\W|$)")
_BOUND = re.compile(
    r"\b(after|from|before|until|till) (.+?)(?= (?:and )?(?:after|from|before|until|till) |$)"
)
_EXCEPT = re.compile(r"\b(?:except|but|other than|apart from|besides)(?: not)?(?: for)? (.+)$")
_FILLER = re.compile(
    rf"\b(?:for|on|of|in|the|my|that|is|there|please|scheduled|planned|{_THINGS})\b|'s\b|[,.!]"
)


@dataclass
class Sweep:
    first: date
    last: date
    day_named: bool
    after: time | str | None = None  # a time, or the name of something on the calendar
    before: time | str | None = None
    kept: list[str] = field(default_factory=list)


def read_sweep(sentence: str, now: datetime) -> Sweep | str | None:
    """What to clear. None if it's about something else, or the words that made no sense."""
    text = re.sub(r"\s+", " ", sentence.lower().replace("’", "'")).strip(" .!?")
    start = _START.fullmatch(text)
    if not start or not (what := _WHAT.match(start["rest"])):
        return None
    rest = start["rest"][what.end() :]
    one_thing = what[0] and not re.match(r"everything|all", what[0])
    if one_thing and (found := re.match(r" (\w+)", rest)):
        # "the day trip" or "schedule review" is the name of one thing.
        known = rf"{_DAY}|after|from|before|until|till|between|on|for|of|in|that|planned|scheduled"
        known += r"|except|but|other|apart|besides|please|week|next|this|\d.*|\w{3,9}day"
        if not re.fullmatch(known, found[1]):
            return None

    kept = []
    if found := _EXCEPT.search(rest):
        names = re.split(r",? and |, ?", found[1])
        kept = [name for part in names if (name := _clean(part))]
        rest = rest[: found.start()]

    today = now.date()
    sweep = Sweep(today, today, day_named=False, kept=kept)
    text = f"{what[0]} {rest}"
    if found := find_date(text, today):
        day, phrase = found
        sweep.first = sweep.last = day
        sweep.day_named = True
        text = text.replace(phrase, " ")
        if re.search(r"\bweek\b", text):
            sweep.first = day - timedelta(days=day.weekday())
            sweep.last = sweep.first + timedelta(days=6)
            text = re.sub(r"\bweek\b", " ", text)
    elif re.search(r"\bweek after (?:the )?next\b", text):
        sweep.first, sweep.last = read_days("week after next", today)
        sweep.day_named = True
        text = re.sub(r"\bweek after (?:the )?next\b", " ", text)
    elif day := re.search(rf"\b{_DAY}\b", text):
        sweep.first, sweep.last = _read_day(day[0], today)
        sweep.day_named = True
        text = text[: day.start()] + " " + text[day.end() :]
        if day[0] == "tonight":
            sweep.after = time(17)
    for name, (opens, closes) in _PARTS.items():
        if re.search(rf"\b{name}\b", text):
            sweep.after = time(opens) if opens else None
            sweep.before = time(closes) if closes < 24 else None
            text = re.sub(rf"\b{name}\b", " ", text)

    text = re.sub(r"\s+", " ", text).strip()
    if found := _BETWEEN.search(text):
        sweep.after, sweep.before = _read_time(found[1]), _read_time(found[2])
        if None in (sweep.after, sweep.before):
            return found[0]
        text = text[: found.start()] + text[found.end() :]
    for found in _BOUND.finditer(text):
        value = re.sub(r"(?: (?:on|in|of|for))+$", "", found[2].strip())
        if re.fullmatch(_TIME, value):
            value = _read_time(value)
        else:
            value = _clean(value)
        if not value:
            return found[0]
        setattr(sweep, "after" if found[1] in ("after", "from") else "before", value)
    text = _BOUND.sub(" ", text)
    text = re.sub(r"\b(?:everything|else|all|whole|entire|rest|day)\b", " ", text)
    left = " ".join(_FILLER.sub(" ", text).split())
    return left or sweep


def _clean(name: str) -> str:
    return re.sub(r"^(?:my|the|for|is|are)\s+", "", name.strip(" ,."))


def _read_day(text: str, today: date) -> tuple[date, date]:
    monday = today - timedelta(days=today.weekday())
    if text in ("this week", "next week"):
        first = monday + timedelta(weeks=text == "next week")
        return first, first + timedelta(days=6)
    if text in ("today", "tonight"):
        return today, today
    if text == "tomorrow":
        return today + timedelta(days=1), today + timedelta(days=1)
    day = today + timedelta(days=(_DAYS.index(text.split()[-1]) - today.weekday()) % 7)
    return day, day


def _read_time(text: str) -> time | None:
    if text in ("noon", "midnight"):
        return time(12 if text == "noon" else 0)
    match = re.fullmatch(r"(\d{1,2})(?:[:.](\d\d))?\s*(?:([ap])\.?m\.?)?", text)
    hour, minute = int(match[1]), int(match[2] or 0)
    if match[3]:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if match[3] == "p" else 0)
    elif hour < 7:
        hour += 12  # "after 3" means the afternoon
    return time(hour, minute) if hour < 24 and minute < 60 else None


def span_of(sweep: Sweep, now: datetime) -> tuple[datetime, datetime]:
    """The whole days asked for, leaving out what has passed."""
    return max(day_start(sweep.first), now), day_end(sweep.last)
