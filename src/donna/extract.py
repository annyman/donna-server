"""Pulls titles, times and durations out of a sentence, using a cloud model.

Only the sentence and today's date are sent. The calendar never leaves this PC.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import httpx

from .config import DAYS, Credentials
from .model import HIGH, LOW, MEDIUM

LEVEL_NAMES = {"low": LOW, "medium": MEDIUM, "high": HIGH}
MAX_DURATION = 24 * 60

PROMPT = """\
You read one sentence typed into a personal calendar and return JSON. Never invent details.

Now: {now:%A %Y-%m-%d %H:%M}
Dates:
{dates}

Return {{"items": [...]}} with one object per separate task, event or reminder. Every object has \
exactly these keys, with null for anything the sentence does not say:

"title": short name in the person's words, without times, dates, durations or "remind me to"
"date": "YYYY-MM-DD", the day it happens
"start_time": "HH:MM", an exact start, such as "at 6"
"after_time": "HH:MM", earliest start. "Morning" is after 06:00 and before 12:00, "afternoon" is \
12:00 to 17:00, "evening" is 17:00 to 22:00
"before_time": "HH:MM", latest finish on that day
"duration_minutes": whole number. "6 to 7:30" is start_time 18:00 and 90 minutes
"deadline_date": "YYYY-MM-DD", for "by", "before" or "due" a day. Do not also set date
"deadline_time": "HH:MM", only with a deadline
"repeat_days": list from {days}, for things that repeat. "Daily" is all seven
"repeat_until": "YYYY-MM-DD", the last day of the repeat
"priority": "low", "medium" or "high", only if they say how important it is
"demand": "low", "medium" or "high", only if they say how hard or draining it is
"unbreakable": true if they say it must not be split or interrupted, false if they say it can be
"done_fraction": 0 to 1, how much of it they say they did
"remaining_minutes": whole number, how much time they say is left
"extra_minutes": whole number, how much longer they say they need

Use 24-hour times. If am or pm is not given, choose the one between 07:00 and 21:59.
{task}
Reply with the JSON object only."""

ADD_TASK = "The person is adding to their calendar."
CHANGE_TASK = """\
The person is changing or reporting on one existing entry, so return exactly one item. Give only \
the new values. In "move Monday's gym to Tuesday at 7", date is Tuesday and start_time is 19:00; \
Monday only says which entry they mean. Set title only if they are renaming it."""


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
        return items

    def changes(self, sentence: str, now: datetime) -> Item:
        return self._extract(sentence, now, CHANGE_TASK)[0]

    def _extract(self, sentence: str, now: datetime, task: str) -> list[Item]:
        dates = "\n".join(f"{now + timedelta(days=n):%A %Y-%m-%d}" for n in range(15))
        prompt = PROMPT.format(now=now, dates=dates, days=json.dumps(DAYS), task=task)
        messages = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": sentence},
        ]
        for attempt in range(2):
            reply = self._complete(messages)
            try:
                return parse_items(reply)
            except ValueError as error:
                if attempt:
                    break
                messages += [
                    {"role": "assistant", "content": reply},
                    {"role": "user", "content": f"That was not valid: {error}. Send it again."},
                ]
        raise Unreadable("The cloud model's answer made no sense. Try wording that differently.")

    def _complete(self, messages: list[dict]) -> str:
        if not self.credentials.llm_key:
            raise CloudError("There's no cloud model key yet. Add DONNA_LLM_API_KEY to .env.")
        body = {"model": self.credentials.llm_model, "messages": messages}
        reply = self._post({**body, "response_format": {"type": "json_object"}})
        if reply.status_code in (400, 422):
            reply = self._post(body)  # not every model has a JSON mode
        if reply.status_code in (401, 403):
            raise CloudError(f"The cloud model refused your key.{_reason(reply)}")
        if reply.status_code == 402:
            model = self.credentials.llm_model
            raise CloudError(f"Your key can't pay for the model {model}.{_reason(reply)}")
        if reply.is_error:
            raise CloudError(f"The cloud model gave error {reply.status_code}.{_reason(reply)}")
        try:
            return reply.json()["choices"][0]["message"]["content"] or ""
        except (ValueError, KeyError, IndexError, TypeError):
            raise CloudError("The cloud model sent something that isn't a chat reply.") from None

    def _post(self, body: dict) -> httpx.Response:
        try:
            return self.client.post(
                f"{self.credentials.llm_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.credentials.llm_key}"},
                json=body,
            )
        except httpx.HTTPError:
            raise CloudError("I can't reach the cloud model.") from None


def _reason(reply: httpx.Response) -> str:
    """The provider's own explanation, which is usually more exact than the status code."""
    try:
        return f" It said: {reply.json()['error']['message'][:400]}"
    except (ValueError, KeyError, TypeError):
        return ""


def parse_items(reply: str) -> list[Item]:
    """Check the model's JSON field by field. Raises ValueError with what is wrong."""
    # Some models think out loud or wrap the JSON in other text, so take just the object.
    text = re.sub(r"<think>.*?</think>", "", reply, flags=re.DOTALL)
    data = json.loads(text[text.find("{") : text.rfind("}") + 1])
    raw_items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(raw_items, list) or not raw_items:
        raise ValueError('expected {"items": [...]} with at least one item')
    return [_parse_item(raw) for raw in raw_items]


def _parse_item(raw: object) -> Item:
    if not isinstance(raw, dict):
        raise ValueError("each item must be an object")
    item = Item()
    for name, convert in _CONVERTERS.items():
        value = raw.get(name)
        if value is None or value == "" or value == []:
            continue
        try:
            setattr(item, name, convert(value))
        except (ValueError, TypeError, KeyError, AttributeError):
            raise ValueError(f"{name} can't be {value!r}") from None
    return item


def _whole(low: int, high: int):
    def convert(value) -> int | None:
        number = round(float(value))
        if not low <= number <= high:
            raise ValueError
        return number or None

    return convert


def _title(value: str) -> str:
    title = " ".join(value.split())[:120]
    return title[:1].upper() + title[1:]


def _time(value: str) -> time:
    parsed = time.fromisoformat("00:00" if value == "24:00" else value)
    return parsed.replace(second=0, microsecond=0, tzinfo=None)


def _fraction(value) -> float:
    number = float(value)
    if not 0 <= number <= 1:
        raise ValueError
    return number


def _boolean(value) -> bool:
    if not isinstance(value, bool):
        raise ValueError
    return value


_CONVERTERS = {
    "title": _title,
    "date": date.fromisoformat,
    "start_time": _time,
    "after_time": _time,
    "before_time": _time,
    "duration_minutes": _whole(0, MAX_DURATION),
    "deadline_date": date.fromisoformat,
    "deadline_time": _time,
    "repeat_days": lambda days: sorted({DAYS.index(day[:3].lower()) for day in days}),
    "repeat_until": date.fromisoformat,
    "priority": lambda level: LEVEL_NAMES[level.lower()],
    "demand": lambda level: LEVEL_NAMES[level.lower()],
    "unbreakable": _boolean,
    "done_fraction": _fraction,
    "remaining_minutes": _whole(0, MAX_DURATION),
    "extra_minutes": _whole(0, MAX_DURATION),
}

_DURATION = re.compile(
    r"^(?:(?P<h>\d+(?:\.\d+)?)\s*(?:h|hr|hrs|hour|hours))?\s*(?:and\s*)?"
    r"(?:(?P<m>\d+)\s*(?:m|min|mins|minute|minutes)?)?$"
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
