"""What Donna says: the plan of a day, and the result of each change."""

from __future__ import annotations

from contextlib import AbstractContextManager
from datetime import date, datetime, time, timedelta
from typing import Protocol

from .calendar import Moved, Outcome
from .config import Settings
from .model import (
    LEVELS,
    Block,
    State,
    Task,
    day_end,
    day_start,
    minutes_between,
)
from .scheduler import round_up

SHORTEST_FREE = 15  # shorter gaps are just the space between tasks


def clock(moment: datetime | time) -> str:
    return f"{moment:%-I:%M %p}"


def length(minutes: int) -> str:
    hours, rest = divmod(minutes, 60)
    if not hours:
        return f"{rest} min"
    return f"{hours}h {rest:02}" if rest else f"{hours}h"


def day_name(day: date, today: date) -> str:
    near = {-1: "Yesterday", 0: "Today", 1: "Tomorrow"}.get((day - today).days)
    return f"{near}, {day:%a %-d %b}" if near else f"{day:%A %-d %b}"


def span(start: datetime, end: datetime) -> str:
    later = f" ({end:%a})" if end.date() > start.date() and end != day_end(start.date()) else ""
    return f"{start:%-I:%M %p} - {end:%-I:%M %p}{later}"


def day_blocks(state: State, day: date) -> list[Block]:
    """Everything that takes up time on one day, in order."""
    opens, closes = day_start(day), day_end(day)
    found = [
        b
        for b in state.blocks
        if state.tasks[b.task_id].status not in ("cancelled", "skipped")
        and b.state != "missed"
        and b.start < closes
        and b.end > opens
    ]
    return sorted(found, key=lambda b: (b.start, b.end))


def free_time(state: State, day: date, now: datetime, settings: Settings):
    """The gaps in the available hours that are left, from now on."""
    busy = [(b.start, b.end) for b in day_blocks(state, day)]
    free = []
    for start, end in settings.windows(day):
        cursor = round_up(max(start, now)) if day == now.date() else start
        for busy_start, busy_end in [*busy, (end, end)]:
            gap_end = min(busy_start, end)
            if day >= now.date() and minutes_between(cursor, gap_end) >= SHORTEST_FREE:
                free.append((cursor, gap_end))
            cursor = max(cursor, busy_end)
    return free


def _level(task: Task, name: str) -> str:
    """A priority or load, with a "?" if Donna is guessing."""
    return LEVELS[getattr(task, name)].capitalize() + (" ?" if name in task.guesses else "")


class Screen(Protocol):
    """Where Donna's answers go. It is up to the client how they look."""

    def say(self, text: str, detail: bool = False) -> None:
        """One line. A detail belongs to the line before it."""

    def thinking(self) -> AbstractContextManager:
        """Wraps the slow parts."""

    def can_undo(self) -> None:
        """The change had side effects that the user may not want."""

    def changed(self, ids: list[int]) -> None:
        """The tasks a change was about."""

    def show_day(self, state: State, day: date, now: datetime, settings: Settings) -> None: ...

    def show_days(
        self, state: State, first: date, count: int, now: datetime, settings: Settings
    ) -> None: ...


def without_slot(state: State, first: date, count: int) -> list[Task]:
    """Tasks that found no room, leaving out repeats on other days."""
    return [
        t
        for t in state.tasks.values()
        if t.status in ("parked", "waiting")
        and (not t.occurrence or first <= t.occurrence < first + timedelta(days=count))
    ]


def _when(blocks, today: date) -> str:
    if not blocks:
        return "no slot"
    return " and ".join(
        f"{day_name(b.start.date(), today)}, {span(b.start, b.end)}" for b in blocks
    )


def show_moves(screen: Screen, moved: list[Moved], now: datetime) -> None:
    for move in moved:
        after = move.after
        title = move.task.title
        if move.task.status in ("cancelled", "skipped"):
            screen.say(f"{title} is off the calendar.", detail=True)
        elif not after:
            screen.say(f"{title} has no slot now.", detail=True)
        else:
            screen.say(f"Moved {title} to {_when(after, now.date())}.", detail=True)


def show_change(screen: Screen, verb: str, outcome: Outcome, now: datetime) -> None:
    task = outcome.task
    if task:
        title = task.title
        blocks = outcome.state.blocks_of(task.id, "planned")
        if task.kind == "reminder" and task.status == "active":
            due = task.fixed_start
            screen.say(f"{verb} {title}: {day_name(due.date(), now.date())}, {due:%-I:%M %p}.")
        elif task.status == "active":
            screen.say(f"{verb} {title}: {_when(blocks, now.date())}.")
        elif task.status in ("parked", "waiting"):
            screen.say(f"{verb} {title}, without a slot for now.")
        else:
            screen.say(f"{verb} {title}.")
        if task.status == "active" and task.kind == "task":
            facts = [f"Priority: {_level(task, 'priority')}", f"Load: {_level(task, 'demand')}"]
            if task.fixed_start:
                facts.append("Fixed")
            else:
                facts.append("Pre-emptive" if task.splittable else "Can move, but not split")
            screen.say("   ".join(facts), detail=True)
    for note in outcome.notes:
        screen.say(note, detail=True)
