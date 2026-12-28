"""A task as lines of text that anyone can type into, whatever the client looks like."""

from __future__ import annotations

from datetime import date, time

from ..agenda import clock, day_name, length
from ..calendar import Problem
from ..model import LEVELS
from ..typed import (
    Unclear,
    read_day,
    read_days,
    read_length,
    read_level,
    read_time,
    read_when,
)
from .wire import BadRequest, repeats, type_of

NOTHING = ("", "none", "no", "any", "-")
TYPES = ("fixed", "pre-emptive", "reminder")

# In the order they are shown. The hints say what can be typed.
LINES = {
    "title": "",
    "type": "fixed, pre-emptive or reminder",
    "length": "such as 45m, 2h or 1h30",
    "day": "such as today, fri or 4 jan",
    "time": "such as 6pm or 18:30. Pre-emptive tasks get it if they can",
    "after": "the earliest time of day, such as 1pm",
    "before": "the latest time of day, such as 9pm",
    "priority": "low, medium or high",
    "load": "how demanding it is: low, medium or high",
    "parts": "yes, no for one go, or the longest part, such as 1h",
    "deadline": "a day, with a time if you like, such as fri 6pm",
    "repeat": "day, weekdays, or mon,wed,fri",
    "until": "the last day it repeats, such as 1 mar",
}
# Other ways to fill them in: a fixed start, a wished one, the longest part, and half a deadline.
MORE = ("at", "around", "max_part", "deadline_day", "deadline_time")


# Reading


def read_fields(form: dict, typed: dict, today: date) -> tuple[dict, dict]:
    """The form with these lines typed in, and what is wrong with the lines that can't be read."""
    if not isinstance(typed, dict):
        raise BadRequest("fields should be an object of lines and what was typed")
    if unknown := typed.keys() - LINES.keys() - set(MORE):
        raise BadRequest(f"unknown field: {', '.join(sorted(unknown))}")
    if not all(isinstance(text, str) for text in typed.values()):
        raise BadRequest("fields should hold text")
    form, problems = dict(form), {}
    if "at" in typed and "around" in typed:
        problems["around"] = "Give a fixed start or a wished one, not both."
    for name in (*LINES, *MORE):  # the type comes before the time
        if name in typed and name not in problems:
            try:
                form |= _read_line(form, name, typed[name].strip(), today)
            except Unclear as problem:
                problems[name] = str(problem)
    return form, problems


def _read_line(form: dict, name: str, text: str, today: date) -> dict:
    plain = text.lower()
    empty = plain in NOTHING

    def moment() -> str | None:
        return None if empty else f"{read_time(text):%H:%M}"

    match name:
        case "title":
            if not text:
                raise Unclear("It needs a title.")
            return {"title": text}
        case "type":
            names = {**{t: t for t in TYPES}, "preemptive": "pre-emptive", "movable": "pre-emptive"}
            found = next((t for n, t in names.items() if plain and n.startswith(plain)), None)
            if found is None:
                raise Unclear("That should be fixed, pre-emptive or reminder.")
            kind = "reminder" if found == "reminder" else "task"
            return {"kind": kind, "fixed": found == "fixed"}
        case "length":
            return {"minutes": read_length(text)}
        case "day" | "until":
            field = "date" if name == "day" else "repeat_until"
            return {field: None if empty else read_day(text, today).isoformat()}
        case "time" | "after" | "before":
            return {name: moment()}
        case "at":
            return {"time": moment(), "fixed": not empty and form["kind"] == "task"}
        case "around":
            return {"time": moment(), "fixed": False}
        case "priority" | "load":
            # Said by the user, so no longer a guess.
            guesses = [guess for guess in form["guesses"] if guess != name]
            return {name: read_level(text), "guesses": guesses}
        case "parts":
            if plain in ("yes", "y", "any"):
                return {"split": True, "max_part": None}
            if plain in ("no", "n", "none", "one go"):
                return {"split": False, "max_part": None}
            return {"split": True, "max_part": read_length(text)}
        case "max_part":
            return {"max_part": None} if empty else {"split": True, "max_part": read_length(text)}
        case "deadline":
            if empty:
                return {"deadline_date": None, "deadline_time": None}
            day, at = read_when(text, today)  # a time alone means today
            return {
                "deadline_date": (day or today).isoformat(),
                "deadline_time": at and f"{at:%H:%M}",
            }
        case "deadline_day":
            if empty:
                return {"deadline_date": None, "deadline_time": None}
            return {"deadline_date": read_day(text, today).isoformat()}
        case "deadline_time":
            day = form["deadline_date"] or (None if empty else today.isoformat())
            return {"deadline_date": day, "deadline_time": moment()}
        case "repeat":
            return {"repeat": [] if empty else read_days(text)}


def read_strictly(form: dict, typed: dict, today: date) -> dict:
    """The form with these lines typed in. Raises the first problem.

    A missing length is no problem, as Donna asks for it as it does for a sentence.
    """
    form, problems = read_fields(form, typed, today)
    if problems:
        raise Problem(next(iter(problems.values())))
    if lacks := missing({**form, "minutes": form["minutes"] or 1}):
        raise Problem(f"It needs a {lacks['name']}.")
    return form


def missing(form: dict) -> dict | None:
    """The line that has to be filled in next, and the question to ask for it."""
    if not form["title"].strip():
        return {"name": "title", "text": "What is it?"}
    if form["kind"] == "task" and not form["minutes"]:
        return {"name": "length", "text": "How long does it take?"}
    if type_of(form) != "pre-emptive" and not form["time"]:
        return {"name": "time", "text": "When does it start?"}
    return None


# Writing


def lines_of(form: dict, today: date) -> list[dict]:
    """Every line with what it says now. What can be typed there is read back the same way."""

    def day(name: str) -> str:
        return day_name(date.fromisoformat(form[name]), today) if form[name] else ""

    def at(name: str) -> str:
        return clock(time.fromisoformat(form[name])) if form[name] else ""

    def level(name: str) -> str:
        return LEVELS[form[name]].capitalize() + (" ?" if name in form["guesses"] else "")

    kind, is_task = type_of(form), form["kind"] == "task"
    parts = "In one go"
    if form["split"]:
        most = form["max_part"]
        parts = f"Can be split, at most {length(most)} at a time" if most else "Can be split"
    texts = {
        "title": form["title"],
        "type": kind.capitalize(),
        "length": length(form["minutes"]) if is_task and form["minutes"] else "",
        "day": day("date"),
        "time": at("time"),
        "after": at("after"),
        "before": at("before"),
        "priority": level("priority") if is_task else "",
        "load": level("load") if is_task else "",
        "parts": parts if kind == "pre-emptive" else "",
        "deadline": ", ".join(filter(None, [day("deadline_date"), at("deadline_time")])),
        "repeat": repeats(form["repeat"]),
        "until": day("repeat_until"),
    }
    return [{"name": name, "text": texts[name], "hint": hint} for name, hint in LINES.items()]
