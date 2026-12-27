"""Pulls titles, times and durations out of a sentence, using a cloud model.

Only the sentence and today's date are sent. The calendar never leaves this PC.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta

import httpx

from .config import DAYS, Credentials
from .model import HIGH, LOW, MEDIUM

log = logging.getLogger(__name__)

LEVEL_NAMES = {"low": LOW, "medium": MEDIUM, "moderate": MEDIUM, "normal": MEDIUM, "high": HIGH}
MAX_DURATION = 24 * 60

PROMPT = """\
You read one sentence typed into a personal calendar and return JSON. Never invent details.

Now: {now:%A %Y-%m-%d %H:%M}
Dates:
{dates}

Return {{"items": [...]}} with one object per separate task, event or reminder. Every object has \
exactly these keys, with null for anything the sentence does not say:

"title": short name in the person's words, without times, dates, durations or "remind me to"
"date": "YYYY-MM-DD", the day it happens, or the first day of something that repeats. Null if \
they name no day
"start_time": "HH:MM", an exact start, such as "at 6". Null for "after 6" or "before 6"
"after_time": "HH:MM", earliest start, such as "after 6". "Morning" is after 06:00 and \
before 12:00, "afternoon" is 12:00 to 17:00, "evening" is 17:00 to 22:00
"before_time": "HH:MM", latest finish on that day
"duration_minutes": whole number. "6 to 7:30" is start_time 18:00 and 90 minutes
"deadline_date": "YYYY-MM-DD", for "by", "before" or "due" a day. Do not also set date
"deadline_time": "HH:MM", only with a deadline
"repeat_days": list from {days}, for things that repeat. "Daily" is all seven
"repeat_until": "YYYY-MM-DD", the last day of the repeat
"priority": "low", "medium" or "high", only if they say how important it is
"demand": "low", "medium" or "high", only if they say how hard or draining it is, or \
what its load is
"unbreakable": true if they say it must be done in one go, false if they say it can be split
"movable": true if they say its time is flexible or it can be moved. Still give the start_time
"max_part_minutes": whole number, the longest they want to do at a time, such as "max 1h at a time"
"done_fraction": 0 to 1, how much of it they say they did
"remaining_minutes": whole number, how much time they say is left
"extra_minutes": whole number, how much longer they say they need

Example, if today were Monday 2026-03-02 and the sentence were "read from 5pm for 45 min":
{{"items": [{{"title": "Read", "date": null, "start_time": "17:00", "after_time": null, \
"before_time": null, "duration_minutes": 45, "deadline_date": null, "deadline_time": null, \
"repeat_days": null, "repeat_until": null, "priority": null, "demand": null, "unbreakable": null, \
"movable": null, "max_part_minutes": null, "done_fraction": null, "remaining_minutes": null, \
"extra_minutes": null}}]}}

The same thing on several days is always one object. In that example, "for the next 3 days, not \
today" would add "date": "2026-03-03", "repeat_days": ["tue", "wed", "thu"] and \
"repeat_until": "2026-03-05".

Use 24-hour times. If am or pm is not given, choose the one between 07:00 and 21:59.
{task}
Reply with the JSON object only."""

ADD_TASK = "The person is adding to their calendar."
CHANGE_TASK = """\
The person is changing or reporting on one existing entry, so return exactly one item. Give only \
the new values. In "move Monday's gym to Tuesday at 7", date is Tuesday and start_time is 19:00; \
Monday only says which entry they mean. Set title only if they are renaming it."""

VIEW_PROMPT = """\
Someone is asking to see part of their calendar. Return JSON with the days they want to see.

Today: {now:%A %Y-%m-%d}
Weeks run from Monday to Sunday:
{weeks}

Return {{"first": "YYYY-MM-DD", "last": "YYYY-MM-DD"}}. For one day, both are that day. For a week \
named by a date in it, such as "the 4th jan week", give the Monday and Sunday around that date. \
If they name no day, week or month, both are null.
Reply with the JSON object only."""


class CloudError(Exception):
    """The cloud model can't be used right now. The sentence is worth keeping."""


class Unreadable(Exception):
    """The model answered, but not with something usable."""


@dataclass
class Item:
    title: str | None = None
    date: date | None = None
    start_time: time | None = None
    after_time: time | None = None
    before_time: time | None = None
    duration_minutes: int | None = None
    deadline_date: date | None = None
    deadline_time: time | None = None
    repeat_days: list[int] | None = None
    repeat_until: date | None = None
    priority: int | None = None
    demand: int | None = None
    unbreakable: bool | None = None
    movable: bool | None = None  # the start time is only a wish
    max_part_minutes: int | None = None
    done_fraction: float | None = None
    remaining_minutes: int | None = None
    extra_minutes: int | None = None


class Extractor:
    def __init__(self, credentials: Credentials, client: httpx.Client | None = None):
        self.credentials = credentials
        self.client = client or httpx.Client(timeout=httpx.Timeout(60, connect=5))

    def new_items(self, sentence: str, now: datetime) -> list[Item]:
        items = [i for i in self._extract(sentence, now, ADD_TASK) if i.title]
        if not items:
            raise Unreadable("I couldn't find a task in that. Try naming what you want to do.")
        items = merge_repeats([heed_bounds(item, sentence) for item in items])
        return heed_movable(items, sentence)

    def changes(self, sentence: str, now: datetime) -> Item:
        item = heed_bounds(self._extract(sentence, now, CHANGE_TASK)[0], sentence)
        return heed_movable([item], sentence)[0]

    def days(self, sentence: str, now: datetime) -> tuple[date, date] | None:
        """The first and last day someone asks to see, or None if they don't say."""
        monday = now.date() - timedelta(days=now.weekday())
        names = {-1: "Last week", 0: "This week", 1: "Next week", 2: "The week after next"}
        weeks = []
        for n in range(-1, 10):
            first = monday + timedelta(weeks=n)
            weeks.append(f"{names.get(n, f'In {n} weeks')}: {first} to {first + timedelta(days=6)}")
        prompt = VIEW_PROMPT.format(now=now, weeks="\n".join(weeks))
        return self._read(prompt, sentence, lambda reply: parse_days(reply, now.date()))

    def _extract(self, sentence: str, now: datetime, task: str) -> list[Item]:
        dates = "\n".join(f"{now + timedelta(days=n):%A %Y-%m-%d}" for n in range(15))
        prompt = PROMPT.format(now=now, dates=dates, days=json.dumps(DAYS), task=task)
        return self._read(prompt, sentence, lambda reply: parse_items(reply, now.date()))

    def _read(self, prompt: str, sentence: str, parse: Callable):
        """Ask the model, giving it one more try if `parse` can't use its answer."""
        messages = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": sentence},
        ]
        problem = ""
        for _ in range(2):
            reply = self._complete(messages)
            try:
                answer = parse(reply)
                log.debug("understood: %s", answer)
                return answer
            except ValueError as error:
                problem = str(error)
                log.debug("unusable answer: %s", problem)
                messages += [
                    {"role": "assistant", "content": reply},
                    {"role": "user", "content": f"That can't be used: {error}. Send it again."},
                ]
        raise Unreadable(
            f"I couldn't use the cloud model's answer: {problem}."
            " Try other wording, or add --dev to see the whole answer."
        )

    def _complete(self, messages: list[dict]) -> str:
        if not self.credentials.llm_key:
            raise CloudError("There's no cloud model key yet. Add DONNA_LLM_API_KEY to .env.")
        body = {"model": self.credentials.llm_model, "messages": messages}
        json_mode = {"response_format": {"type": "json_object"}}
        reasoning = {"reasoning_effort": self.credentials.llm_reasoning}
        if self.credentials.llm_reasoning == "default":
            reasoning = {}
        # Not every model takes these settings, so drop them one at a time if refused.
        for extras in ({**json_mode, **reasoning}, json_mode, {}):
            reply = self._post({**body, **extras})
            if reply.status_code not in (400, 422):
                break
        if reply.status_code in (401, 403):
            raise CloudError(f"The cloud model refused your key.{_reason(reply)}")
        if reply.status_code == 402:
            model = self.credentials.llm_model
            raise CloudError(f"Your key can't pay for the model {model}.{_reason(reply)}")
        if reply.is_error:
            raise CloudError(f"The cloud model gave error {reply.status_code}.{_reason(reply)}")
        try:
            content = reply.json()["choices"][0]["message"]["content"] or ""
            if isinstance(content, list):
                content = "".join(part.get("text") or "" for part in content)
            if reply.headers.get("X-Pollinations-Notice"):
                # Pollinations words some refusals as if the model had said them.
                raise CloudError(f"The cloud model can't be used. It said: {content[:400]}")
            return content
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise CloudError("The cloud model sent something that isn't a chat reply.") from None

    def _post(self, body: dict) -> httpx.Response:
        url = f"{self.credentials.llm_url}/chat/completions"
        log.debug("cloud request to %s: %s", url, json.dumps(body, ensure_ascii=False))
        try:
            reply = self.client.post(
                url, headers={"Authorization": f"Bearer {self.credentials.llm_key}"}, json=body
            )
            log.debug("cloud reply %s: %s", reply.status_code, reply.text)
            return reply
        except httpx.HTTPError as error:
            log.debug("cloud request failed: %r", error)
            raise CloudError("I can't reach the cloud model.") from None


def _reason(reply: httpx.Response) -> str:
    """The provider's own explanation, which is usually more exact than the status code."""
    try:
        return f" It said: {reply.json()['error']['message'][:400]}"
    except (ValueError, KeyError, TypeError):
        return ""


def parse_items(reply: str, today: date) -> list[Item]:
    """Read the model's answer field by field. Raises ValueError with what is wrong.

    Models vary in how closely they follow the format, so anything with one clear meaning is
    accepted. A wrong time or date is an error, because leaving it out would change the task.
    """
    items = [_parse_item(raw, today) for raw in _find_items(reply)]
    if not items:
        raise ValueError("it has no items")
    return items


def parse_days(reply: str, today: date) -> tuple[date, date] | None:
    """Read the first and last day from the model's answer. Raises ValueError if it has none."""
    for data in _find_json(reply):
        if isinstance(data, dict) and data.keys() & {"first", "last"}:
            break
    else:
        raise ValueError("it has no JSON with first and last")
    first, last = data.get("first"), data.get("last")
    if not (first or last):
        return None
    try:
        days = [_read_date(str(value).strip(), today) for value in (first or last, last or first)]
    except ValueError:
        raise ValueError(f"first {first!r} and last {last!r} aren't both dates") from None
    return min(days), max(days)


_CLOCK = r"(\d{1,2})(?:[:.](\d\d))?(?!\d)\s*(?:([ap])\.?m\b)?"
_AFTER = re.compile(rf"\b(?:after|not before|later than|earliest)(?: at)? {_CLOCK}")
_BEFORE = re.compile(rf"(?<!not )\b(?:before|not after|earlier than) {_CLOCK}")
_EXACTLY = re.compile(rf"(?:\bat|\bfrom|@) ?{_CLOCK}")


def heed_bounds(item: Item, sentence: str) -> Item:
    """Models sometimes turn "after 11 am" into a start at 11, which would fix the task there."""
    start, text = item.start_time, sentence.lower()

    def says(pattern: re.Pattern) -> bool:
        for hour, minute, half in pattern.findall(text):
            same_half = not half or (half == "p") == (start.hour >= 12)
            if same_half and (int(hour) % 12, int(minute or 0)) == (start.hour % 12, start.minute):
                return True
        return False

    if start is None or says(_EXACTLY):
        return item
    if says(_AFTER):
        return replace(item, start_time=None, after_time=start)
    if says(_BEFORE):
        return replace(item, start_time=None, before_time=start)
    return item


_MOVABLE = re.compile(
    r"(?<!not )(?<!n't )\b(?:movable|moveable|flexible|pre-?emptive|pre-?emptible)\b"
    r"|\b(?:can|could|may) (?:be )?(?:moved?|shift(?:ed)?)\b"
    r"|\b(?:not|isn't|isnt|doesn't have to be) fixed\b"
)


def heed_movable(items: list[Item], sentence: str) -> list[Item]:
    """Make sure "movable" is heard. It is about the last task named before it."""
    text = sentence.lower().replace("’", "'")
    items = list(items)
    for found in _MOVABLE.finditer(text):
        named = [text.rfind((item.title or "").lower(), 0, found.start()) for item in items]
        last = named.index(max(named))
        items[last] = replace(items[last], movable=True)
    return items


def merge_repeats(items: list[Item]) -> list[Item]:
    """Join items that are the same thing on different days, which models sometimes list apart."""
    groups: dict[tuple, list[Item]] = {}
    for item in items:
        same = (item.title.casefold(), item.start_time, item.after_time, item.before_time)
        groups.setdefault((*same, item.duration_minutes, item.deadline_date), []).append(item)
    merged = []
    for group in groups.values():
        joined = _join(group) if len(group) > 1 else None
        merged += [joined] if joined else group
    return merged


def _join(group: list[Item]) -> Item | None:
    """One item covering every day in the group, or None if a weekly pattern can't express it."""
    dates = {item.date for item in group if item.date}
    ends = [item.repeat_until for item in group]
    days = {day for item in group for day in item.repeat_days or []}
    first = min(dates, default=None)
    if all(item.repeat_days for item in group) and not all(ends):
        last = None  # "every Monday" and "every Friday"
    elif dates:
        last = max([*dates, *(end for end in ends if end)])
        if last - first > timedelta(days=6):
            return None
        days |= {day.weekday() for day in dates}
    else:
        return None
    return replace(group[0], date=first, repeat_days=sorted(days), repeat_until=last)


def _find_json(reply: str) -> Iterator:
    """Every piece of JSON in the text, whatever surrounds or wraps it."""
    text = re.sub(r"<think>.*?</think>", "", reply, flags=re.DOTALL)
    if not text.strip():
        raise ValueError("it was empty")
    decoder = json.JSONDecoder()
    for start in re.finditer(r"[{\[]", text):
        try:
            yield decoder.raw_decode(text, start.start())[0]
        except ValueError:
            continue


def _find_items(reply: str) -> list[dict]:
    """The first JSON in the text that holds items."""
    for data in _find_json(reply):
        if isinstance(data, dict):
            data = data.get("items", data.get("item", data))
        raw_items = data if isinstance(data, list) else [data]
        if raw_items and all(isinstance(i, dict) and i.keys() & _READERS.keys() for i in raw_items):
            return raw_items
    raise ValueError("it has no JSON that describes a task")


def _parse_item(raw: dict, today: date) -> Item:
    item = Item()
    for name, read in _READERS.items():
        value = raw.get(name)
        if isinstance(value, str):
            value = value.strip()
        if value in (None, "", []) or str(value).lower() in ("null", "none", "n/a", "unknown"):
            continue
        try:
            setattr(item, name, read(value, today))
        except (ValueError, TypeError, KeyError, AttributeError):
            if name not in _OPTIONAL:
                raise ValueError(f"{name} can't be {value!r}") from None
            log.debug("ignored %s: %r", name, value)
    return item


def _read_title(value, today: date) -> str:
    title = " ".join(str(value).split())[:120]
    return title[:1].upper() + title[1:]


def _read_date(value: str, today: date) -> date:
    word = value.lower().removeprefix("next ").removeprefix("this ")
    if word in ("today", "tonight"):
        return today
    if word == "tomorrow":
        return today + timedelta(days=1)
    if word[:3] in DAYS and word.isalpha() and word.endswith("day"):
        return today + timedelta(days=(DAYS.index(word[:3]) - today.weekday()) % 7)
    return date.fromisoformat(re.split(r"[T ]", value)[0])


def _read_time(value: str, today: date) -> time:
    text = re.split(r"[T ](?=\d)", value)[-1].lower().replace(".", "")
    if match := re.fullmatch(r"(\d{1,2})(?::(\d\d))?\s*([ap])m", text):
        hour, minute = int(match[1]), int(match[2] or 0)
        if not 1 <= hour <= 12:
            raise ValueError
        return time(hour % 12 + (12 if match[3] == "p" else 0), minute)
    match = re.match(r"(\d{1,2}):(\d\d)(?::\d\d(?:\d+)?)?(?:z|[+-]\d\d:?\d\d)?$", text)
    if not match:
        raise ValueError
    return time(int(match[1]) % 24 if match[1] == "24" else int(match[1]), int(match[2]))


def _read_minutes(value, today: date) -> int | None:
    if isinstance(value, str) and not re.fullmatch(r"[\d.]+", value):
        minutes = parse_duration(value)
        if minutes is None:
            raise ValueError
        return minutes
    number = round(float(value))
    if not 0 <= number <= MAX_DURATION:
        raise ValueError
    return number or None


def _read_days(value, today: date) -> list[int]:
    words = re.findall(r"[a-z]+", value.lower()) if isinstance(value, str) else value
    days = set()
    for word in words:
        word = word.lower()
        if word in ("daily", "everyday", "every", "all"):
            days |= set(range(7))
        elif word in ("weekday", "weekdays"):
            days |= set(range(5))
        elif word in ("weekend", "weekends"):
            days |= {5, 6}
        elif word != "and":
            days.add(DAYS.index(word[:3]))
    return sorted(days)


def _read_level(value: str, today: date) -> int:
    return LEVEL_NAMES[value.lower()]


def _read_fraction(value, today: date) -> float:
    percent = isinstance(value, str) and value.endswith("%")
    number = float(value.rstrip("%")) / 100 if percent else float(value)
    if not 0 <= number <= 1:
        raise ValueError
    return number


def _read_boolean(value, today: date) -> bool:
    return {"true": True, "false": False, "yes": True, "no": False}[str(value).lower()]


_READERS = {
    "title": _read_title,
    "date": _read_date,
    "start_time": _read_time,
    "after_time": _read_time,
    "before_time": _read_time,
    "duration_minutes": _read_minutes,
    "deadline_date": _read_date,
    "deadline_time": _read_time,
    "repeat_days": _read_days,
    "repeat_until": _read_date,
    "priority": _read_level,
    "demand": _read_level,
    "unbreakable": _read_boolean,
    "movable": _read_boolean,
    "max_part_minutes": _read_minutes,
    "done_fraction": _read_fraction,
    "remaining_minutes": _read_minutes,
    "extra_minutes": _read_minutes,
}
# Safe to do without: clef-flash guesses these instead.
_OPTIONAL = {"priority", "demand", "unbreakable", "movable", "max_part_minutes"}

_DURATION = re.compile(
    r"^(?:(?P<h>\d+(?:\.\d+)?)\s*h[a-z]*)?\s*(?:and\s*)?"
    r"(?:(?P<m>\d+)\s*(?:m(?!o)[a-z]*)?)?$"
)
_WORDS = {
    "half an hour": 30,
    "half hour": 30,
    "an hour": 60,
    "one hour": 60,
    "an hour and a half": 90,
}


def parse_duration(text: str) -> int | None:
    """Read an answer like "2h", "1h30", "45 min" or "90". None if it isn't a duration."""
    text = text.strip().lower()
    if text in _WORDS:
        return _WORDS[text]
    if clock := re.fullmatch(r"(\d+):(\d\d)", text):
        minutes = int(clock[1]) * 60 + int(clock[2])
    elif (match := _DURATION.match(text)) and (match["h"] or match["m"]):
        minutes = round(float(match["h"] or 0) * 60) + int(match["m"] or 0)
    else:
        return None
    return minutes if 0 < minutes <= MAX_DURATION else None
