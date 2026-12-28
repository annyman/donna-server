"""How tasks and days look as JSON. A task is written the same way in both directions."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from ..agenda import day_blocks, free_time, without_slot
from ..config import Settings
from ..decide import Guess, Traits
from ..extract import MAX_DURATION, Item
from ..model import HIGH, LOW, MEDIUM, Block, State, Task, minutes_between
from ..typed import DAYS
from .pick import start_of

# When a task happens. Editing anything else leaves its times alone.
TIMING = ("fixed", "date", "time", "after", "before")
BLANK = {
    "title": "",
    "kind": "task",  # or "reminder"
    "minutes": None,
    "fixed": False,
    "date": None,
    "time": None,  # the start if fixed, else the time it should have if possible
    "after": None,
    "before": None,
    "priority": MEDIUM,
    "load": MEDIUM,
    "split": True,
    "max_part": None,
    "deadline_date": None,
    "deadline_time": None,
    "repeat": [],  # Monday is 0
    "repeat_until": None,
    "guesses": [],  # "priority" and "load", if clef-flash wasn't sure
}
_GUESSED = {"priority": "priority", "load": "demand"}


def type_of(form: dict) -> str:
    if form["kind"] == "reminder":
        return "reminder"
    return "fixed" if form["fixed"] else "pre-emptive"


def repeats(days: list[int]) -> str:
    if not days:
        return ""
    return "every day" if len(days) == 7 else "every " + ", ".join(DAYS[d].title() for d in days)


class BadRequest(Exception):
    """The client sent something that makes no sense. Its fault, not the user's."""


def moment(value: datetime | None) -> str | None:
    return value and value.isoformat(timespec="minutes")


def _clock(value: time | None) -> str | None:
    return None if value is None else f"{value:%H:%M}"


# Reading


def checked(form: dict, name: str, read, what: str):
    value = form.get(name)
    if value is None or value == "":
        return None
    try:
        return read(value)
    except (TypeError, ValueError):
        raise BadRequest(f"{name} should be {what}, not {value!r}") from None


def whole(low: int, high: int):
    def read(value) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ValueError
        return value

    return read


def _days(value) -> list[int]:
    return sorted({whole(0, 6)(day) for day in value})


def read_time(value) -> time:
    found = time.fromisoformat(value)
    if found.tzinfo:
        raise ValueError
    return found.replace(second=0, microsecond=0)


def read_moment(value) -> datetime:
    found = datetime.fromisoformat(value)
    if found.tzinfo:
        raise ValueError  # everything here is in the PC's own time
    return found.replace(second=0, microsecond=0)


def read_task(form: dict) -> tuple[Item, Traits, list[str]]:
    """A form as the item and traits that a sentence would have given, and what was guessed."""
    if not isinstance(form, dict):
        raise BadRequest("a task should be an object")
    if unknown := form.keys() - BLANK.keys():
        raise BadRequest(f"unknown field: {', '.join(sorted(unknown))}")
    form = {**BLANK, **form}
    title = form["title"].strip() if isinstance(form["title"], str) else ""
    if not title:
        raise BadRequest("the task needs a title")
    if form["kind"] not in ("task", "reminder"):
        raise BadRequest('kind should be "task" or "reminder"')
    for name in ("fixed", "split"):
        if not isinstance(form[name], bool):
            raise BadRequest(f"{name} should be true or false")
    reminder = form["kind"] == "reminder"
    clock = "a time such as 13:30"
    day = "a date such as 2026-12-31"
    level = whole(LOW, HIGH)
    item = Item(
        title=title,
        date=checked(form, "date", date.fromisoformat, day),
        start_time=checked(form, "time", read_time, clock),
        repeat_days=checked(form, "repeat", _days, "a list of days from 0 to 6") or None,
        repeat_until=checked(form, "repeat_until", date.fromisoformat, day),
    )
    priority = checked(form, "priority", level, "1, 2 or 3") or MEDIUM
    load = checked(form, "load", level, "1, 2 or 3") or MEDIUM
    if (reminder or form["fixed"]) and item.start_time is None:
        raise BadRequest("a reminder or a fixed task needs a time")
    if not reminder:
        length = whole(1, MAX_DURATION)
        item.duration_minutes = checked(form, "minutes", length, "a whole number of minutes")
        item.max_part_minutes = checked(form, "max_part", length, "a whole number of minutes")
        item.unbreakable = not form["split"]
        item.priority, item.demand = priority, load
        item.movable = not form["fixed"]
        if not form["fixed"]:
            item.after_time = checked(form, "after", read_time, clock)
            item.before_time = checked(form, "before", read_time, clock)
        item.deadline_date = checked(form, "deadline_date", date.fromisoformat, day)
        item.deadline_time = checked(form, "deadline_time", read_time, clock)
    sure = Guess(False, 1.0)
    traits = Traits(Guess(reminder, 1.0), Guess(load, 1.0), Guess(priority, 1.0), urgent=sure)
    guesses = [_GUESSED[name] for name in form["guesses"] or [] if name in _GUESSED]
    return item, traits, guesses


# Writing


def form_of(item: Item, traits: Traits, sure) -> dict:
    """What a sentence was understood as, ready for the user to correct."""
    reminder = bool(traits.reminder.value) and not item.duration_minutes
    guesses = []
    if not reminder:
        if item.priority is None and not sure(traits.priority):
            guesses.append("priority")
        if item.demand is None and not sure(traits.demand):
            guesses.append("load")
    start = item.start_time or (item.after_time if reminder else None)
    return {
        **BLANK,
        "title": item.title,
        "kind": "reminder" if reminder else "task",
        "minutes": item.duration_minutes,
        "fixed": bool(item.start_time) and not item.movable and not reminder,
        "date": item.date and item.date.isoformat(),
        "time": _clock(start),
        "after": None if reminder else _clock(item.after_time),
        "before": None if reminder else _clock(item.before_time),
        "priority": item.priority or traits.priority.value,
        "load": item.demand or traits.demand.value,
        "split": not item.unbreakable,
        "max_part": item.max_part_minutes,
        "deadline_date": item.deadline_date and item.deadline_date.isoformat(),
        "deadline_time": _clock(item.deadline_time),
        "repeat": item.repeat_days or [],
        "repeat_until": item.repeat_until and item.repeat_until.isoformat(),
        "guesses": guesses,
    }


def task_form(state: State, task: Task) -> dict:
    """The form that would make this task. For a repeat, it is about the whole routine's days."""
    series = state.series.get(task.series_id) if task.series_id else None
    start = task.fixed_start or task.wanted
    day = task.occurrence or (start or task.not_before or datetime.min).date()
    return {
        "title": task.title,
        "kind": task.kind,
        "minutes": task.duration or None,
        "fixed": bool(task.fixed_start) and task.kind == "task",
        "date": day.isoformat() if day != date.min else None,
        "time": _clock(start and start.time()),
        "after": _clock(task.after),
        "before": _clock(task.before),
        "priority": task.priority,
        "load": task.demand,
        "split": task.splittable,
        "max_part": task.max_chunk,
        "deadline_date": task.deadline and task.deadline.date().isoformat(),
        "deadline_time": _clock(task.deadline and task.deadline.time()),
        "repeat": list(series.days) if series else [],
        "repeat_until": series.until.isoformat() if series and series.until else None,
        "guesses": [name for name, inner in _GUESSED.items() if inner in task.guesses],
    }


def task_view(state: State, task: Task) -> dict:
    form = task_form(state, task)
    return {
        **form,
        "id": task.id,
        "type": type_of(form),
        "repeats": repeats(form["repeat"]),
        "series": task.series_id,
        "status": task.status,
        "minutes_left": max(state.remaining(task), 0) if task.kind == "task" else None,
        "open": task.open,
    }


def task_detail(state: State, task: Task, now: datetime) -> dict:
    """A task with all the times it has or had, and the one that counts now."""
    return {
        **task_view(state, task),
        "start": moment(start_of(state, task, now)),
        "times": [
            {"start": moment(b.start), "end": moment(b.end), "state": b.state}
            for b in state.blocks_of(task.id)
        ],
    }


def _rounds(block: Block, size: int) -> list[int] | None:
    """The minutes of each round, if it has short breaks inside."""
    if block.work is None:
        return None
    count, rest = divmod(block.work, size)
    return [size] * count + [rest] * bool(rest)


def block_view(state: State, block: Block, now: datetime, settings: Settings) -> dict:
    task = state.tasks[block.task_id]
    parts = [b for b in state.blocks_of(task.id) if b.state != "missed"]
    return {
        "start": moment(block.start),
        "end": moment(block.end),
        "when": "past" if block.end <= now else "now" if block.start <= now else "next",
        "work": block.effort,
        "rounds": _rounds(block, settings.round_minutes),
        "part": parts.index(block) + 1,
        "parts": len(parts),
        "task": task_view(state, task),
    }


def day_view(state: State, day: date, now: datetime, settings: Settings) -> dict:
    """One day, with everything in order."""
    opens = datetime.combine(day, time())
    reminders = [
        task_view(state, task)
        for task in state.tasks.values()
        if task.kind == "reminder"
        and task.status != "cancelled"
        and opens <= task.fixed_start < opens + timedelta(days=1)
    ]
    return {
        "date": day.isoformat(),
        "hours": [[moment(start), moment(end)] for start, end in settings.windows(day)],
        "blocks": [block_view(state, b, now, settings) for b in day_blocks(state, day)],
        "free": [[moment(a), moment(b)] for a, b in free_time(state, day, now, settings)],
        "reminders": sorted(reminders, key=lambda r: r["time"]),
        "work": sum(
            b.effort for b in day_blocks(state, day) if state.tasks[b.task_id].kind == "task"
        ),
    }


def _progress(block: Block, now: datetime, settings: Settings) -> dict:
    """How far a block is: the minutes done in each round, and the rest you're in, if any."""
    sizes = _rounds(block, settings.round_minutes) or [block.effort]
    number, into = 1, minutes_between(block.start, now)
    if block.work is not None:
        lap = settings.round_minutes + settings.rest_minutes
        laps, into = divmod(into, lap)
        number = min(laps + 1, len(sizes))
        into = into if laps < len(sizes) else sizes[-1]
    size = sizes[number - 1]
    resting = block.work is not None and into >= size and number < len(sizes)
    return {
        "round": number,
        "rounds": len(sizes),
        "rest_left": lap - into if resting else 0,
        "sizes": sizes,
        "done": [*sizes[: number - 1], min(into, size), *[0] * (len(sizes) - number)],
    }


def now_view(state: State, now: datetime, settings: Settings) -> dict:
    """What is on at this moment, and what follows it."""
    ahead = sorted(
        (
            b
            for b in state.blocks
            if b.state == "planned"
            and b.end > now
            and state.tasks[b.task_id].status in ("active", "waiting")
        ),
        key=lambda b: b.start,
    )
    current = next((b for b in ahead if b.start <= now), None)
    following = next((b for b in ahead if b.start > now), None)
    view = {"now": moment(now), "current": None, "next": None}
    if current:
        view["current"] = block_view(state, current, now, settings)
        view["current"]["minutes_left"] = minutes_between(now, current.end)
        view["current"]["progress"] = _progress(current, now, settings)
    if following:
        view["next"] = block_view(state, following, now, settings)
        view["next"]["minutes_until"] = minutes_between(now, following.start)
    return view


def plan_view(state: State, first: date, count: int, now: datetime, settings: Settings) -> dict:
    return {
        **now_view(state, now, settings),
        "days": [day_view(state, first + timedelta(days=n), now, settings) for n in range(count)],
        "no_slot": [task_view(state, task) for task in without_slot(state, first, count)],
    }
