"""Reads remarks about right now, like "having lunch, 40 min" or "i did nothing since 3".

These come up many times a day, so clear wordings are read here at once, without any model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from .extract import parse_duration
from .model import day_end, day_start

PAUSE, BACK, LOST, HOURS = "pause", "back", "lost", "hours"

_OPENING = r"(?:(?:ok|okay|hey|hi|so|well|and|donna)[, ]+)*"
_BREAK = (
    r"breakfast|brunch|lunch|dinner|supper|meal|food|snack|tea|coffee|nap|shower|bath|walk"
    r"|rest|prayers?|break"
)
_LENGTH = (
    r"(?:\d+(?:\.\d+)?\s*h[a-z]*\s*(?:and\s*)?(?:\d+\s*(?:m[a-z]*)?)?|\d+\s*m[a-z]*"
    r"|half an? hour|an hour and a half|(?:an|one) hour)"
)
_TIME = r"(?:noon|midnight|\d{1,2}(?:[:.]\d\d)?\s*(?:[ap]\.?m\.?)?)"
_PAUSE = re.compile(
    rf"{_OPENING}(?:i'?m |i am |im |i'?ll be )?(?:just )?"
    r"(?P<verb>having |eating |taking |going for |going on |getting |grabbing |on |off for )?"
    r"(?:(?:a|an|my|some|quick|short|long|little|small|\d+ ?m[a-z]*) )*"
    rf"(?P<what>{_BREAK})(?: break)?(?P<rest>.*)"
)
_FILLER = re.compile(r"\b(?:right now|now|for|please|about|around|like|maybe|of|a|going to be)\b")
_BACK = re.compile(
    rf"{_OPENING}(?:(?:i'?m|i am|im) )?back(?: now| again| to work| at it)*"
    rf"(?: from (?:my |the |a )?(?:{_BREAK}))?(?: now)?"
)
_NOTHING = re.compile(
    r"\b(?:did|done|got|get|do|have)\b.*\b(?:nothing|no work|not a thing|anything|any work)\b"
    r"|\bno work\b"
)
_LOST = re.compile(
    r"\b(?:distracted|wasted|lost|procrastinat\w+|zoned out|doom ?scroll\w*|overslept)\b"
)
_LOST_NOT = re.compile(r"\b(?:tomorrow|yesterday|find|found)\b")
_SINCE = re.compile(rf"\bsince (?:about |around )?(?P<time>{_TIME})(?P<rest>.*)")
_ONLY = re.compile(
    r"\bi(?:'ve| have)? only (?:did|done|finished|managed|got through|completed) (?:my |the )?(.+)"
    r"|\bnothing (?:today )?(?:except|but|other than|apart from) (?:my |the )?(.+)"
)
_PARTLY = re.compile(r"\d|\b(?:half|part|some|bit|little|quarter|most)\b")
_HOURS = re.compile(
    rf"{_OPENING}(?:i(?:'ll| can| could| will| want to| wanna| am going to)? )?(?P<only>only )?"
    r"(?:can )?(?:work|keep going|go on|continue|keep working|stay up)(?P<only2> only)?"
    rf" (?:till|until|til|up to) (?P<time>{_TIME})(?: (?P<day>today|tonight|tomorrow))?"
)


@dataclass
class Aside:
    kind: str
    title: str = "Break"
    minutes: int | None = None
    since: datetime | None = None
    kept: str | None = None  # the one thing they did do
    end: datetime | None = None


def read_aside(sentence: str, now: datetime, closes: datetime) -> Aside | None:
    """What the user says is happening, or None if it isn't clearly about now.

    `closes` is when today's available hours end.
    """
    text = re.sub(r"\s+", " ", sentence.lower().replace("’", "'")).strip(" .!?")
    if _BACK.fullmatch(text):
        return Aside(BACK)
    if match := _HOURS.fullmatch(text):
        shorter = bool(match["only"] or match["only2"])
        return Aside(HOURS, end=read_end(sentence, now, closes, shorter))
    if match := _ONLY.search(text):
        kept = match[1] or match[2]
        since = read_since(kept, now)
        kept = re.split(r" since | today\b| so far\b", kept)[0]
        if not _PARTLY.search(kept):
            return Aside(LOST, since=since or day_start(now.date()), kept=kept)
        return None
    if _NOTHING.search(text) and (since := read_since(text, now)):
        return Aside(LOST, since=since)
    if _LOST.search(text) and not _LOST_NOT.search(text):
        if since := read_since(text, now) or read_lost_length(text, now):
            return Aside(LOST, since=since)
    if (match := _PAUSE.fullmatch(text)) and (match["verb"] or re.search(r"\bnow\b", text)):
        rest = re.sub(_LENGTH, "", match["rest"])
        if not _FILLER.sub("", rest).strip(" ,.-"):
            return Aside(PAUSE, title=break_name(text), minutes=find_length(text))
    return None


def break_name(sentence: str) -> str:
    found = re.search(rf"\b(?:{_BREAK})\b", sentence.lower())
    return found[0].capitalize() if found else "Break"


def find_length(sentence: str) -> int | None:
    found = re.search(rf"\b{_LENGTH}", sentence.lower())
    return parse_duration(found[0].strip()) if found else None


def read_lost_length(sentence: str, now: datetime) -> datetime | None:
    minutes = find_length(sentence)
    return now - timedelta(minutes=minutes) if minutes else None


def read_since(sentence: str, now: datetime) -> datetime | None:
    """The latest moment that "since 3" can mean."""
    text = sentence.lower()
    if re.search(r"\bsince (?:this |the )?morning\b|\ball day\b", text):
        return day_start(now.date())
    if not (match := _SINCE.search(text)):
        return None
    past = [moment for moment in _readings(match["time"], now) if moment < now]
    return max(past, default=None)


def read_end(sentence: str, now: datetime, closes: datetime, shorter=False) -> datetime | None:
    """When the user means to stop. "Till 11" is 11 pm unless they are cutting the day short."""
    text = sentence.lower()
    found = re.findall(rf"\b(?:till|until|til|to|at) ({_TIME})", text)
    if not found:
        return None
    if re.search(r"\btomorrow\b", text):
        now, closes = day_start((now + timedelta(days=1)).date()), closes + timedelta(days=1)
    ends = sorted(moment for moment in _readings(found[-1], now, ending=True) if moment > now)
    longer = [moment for moment in ends if moment > closes]
    return (ends if shorter else longer or ends or [None])[0] if ends else None


def _readings(text: str, now: datetime, ending=False) -> list[datetime]:
    """Every moment today that a time can mean."""
    text = text.strip()
    if text == "noon":
        return [datetime.combine(now.date(), time(12))]
    midnight = day_end(now.date()) if ending else day_start(now.date())
    if text == "midnight":
        return [midnight]
    match = re.fullmatch(r"(\d{1,2})(?:[:.](\d\d))?\s*(?:([ap])\.?m\.?)?", text)
    hour, minute, half = int(match[1]), int(match[2] or 0), match[3]
    if hour > 24 or minute > 59 or (half and not 1 <= hour <= 12):
        return []
    if half:
        hours = [hour % 12 + (12 if half == "p" else 0)]
    elif 1 <= hour <= 12:
        hours = [hour % 12, hour % 12 + 12]
    else:
        hours = [hour % 24]
    found = [datetime.combine(now.date(), time(h, minute)) for h in hours]
    # "Till midnight" or "till 1 am" means the end of today, as a day stops there.
    return [midnight if ending and moment.hour < 4 else moment for moment in found]
