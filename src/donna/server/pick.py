"""Which tasks there are to choose from, and which one someone means."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta

from ..agenda import clock, day_name
from ..calendar import Problem
from ..model import State, Task
from ..typed import Unclear

LATELY = timedelta(days=1)
OVER = ("done", "skipped")
MOST_CHOICES = 9


def start_of(state: State, task: Task, now: datetime) -> datetime | None:
    """When it is on next, or else when it was on last."""
    if task.kind == "reminder":
        return task.fixed_start
    blocks = state.blocks_of(task.id)
    ahead = min((b.start for b in blocks if b.end > now), default=None)
    return ahead or max((b.start for b in blocks), default=None)


def listed(state: State, now: datetime, every: bool = False) -> list[Task]:
    """What is still to be done or was on lately, soonest first.

    A routine is there once, with its next day, unless every one is asked for.
    """
    found = []
    for task in state.tasks.values():
        lately = any(b.end > now - LATELY for b in state.blocks_of(task.id))
        if task.kind != "break" and (
            task.status in ("active", "waiting", "parked") or (task.status in OVER and lately)
        ):
            start = start_of(state, task, now)
            found.append((start is None, start or now, task.id, task))
    tasks = [entry[-1] for entry in sorted(found, key=lambda entry: entry[:3])]
    return tasks if every else _once(t for t in tasks if not (t.series_id and t.status in OVER))


def _once(tasks) -> list[Task]:
    """Only the first of each routine."""
    firsts = {}
    for task in tasks:
        firsts.setdefault(("routine", task.series_id) if task.series_id else task.id, task)
    return list(firsts.values())


def _is_on(state: State, task: Task, now: datetime) -> bool:
    return any(b.start <= now < b.end for b in state.blocks_of(task.id))


def _began(state: State, task: Task, now: datetime) -> datetime | None:
    """When it was last started, if that wasn't called off already."""
    starts = [b.start for b in state.blocks_of(task.id) if b.state != "missed"]
    return max((start for start in starts if start < now), default=None)


def find(
    state: State,
    now: datetime,
    words: str,
    choose: Callable[[str, list[str]], int | None],
    started: bool = False,
) -> Task | None:
    """The task meant by a name or an id, or the one that is on if nothing is said.

    With `started`, only those that have begun count, latest first. None if the user won't choose.
    """
    tasks = listed(state, now, every=True)
    words = words.strip()
    if words.lstrip("#").isdecimal():
        wanted = int(words.lstrip("#"))
        if task := next((t for t in tasks if t.id == wanted), None):
            return task
        raise Problem(f"There's no task {wanted}.")
    current = [t for t in tasks if _is_on(state, t, now)]
    begun = sorted(
        (t for t in tasks if _began(state, t, now)),
        key=lambda t: _began(state, t, now),
        reverse=True,
    )
    if not words:
        if choice := current or (begun if started else []):
            return choice[0]
        raise Problem("Nothing is on now, so say which task.")
    pool = begun if started else [t for t in tasks if t.status not in OVER]
    name = words.casefold()
    exact = [t for t in pool if t.title.casefold() == name]
    close = [t for t in pool if set(name.split()) <= set(t.title.casefold().split())]
    matches = _once(sorted(exact or close, key=lambda t: not started and t not in current))
    if not matches:
        raise Unclear(f"There's no task called {words}" + (" that has started." * started or "."))
    if len(matches) == 1:
        return matches[0]
    matches = matches[:MOST_CHOICES]
    picked = choose("Which one?", [_describe(state, t, now) for t in matches])
    return None if picked is None else matches[picked]


def _describe(state: State, task: Task, now: datetime) -> str:
    start = start_of(state, task, now)
    return f"{task.title} ({place(start, now.date()) if start else 'no slot'})"


def place(start: datetime, today: date) -> str:
    return f"{day_name(start.date(), today)}, {clock(start)}"
