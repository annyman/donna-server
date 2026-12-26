"""What Donna prints: day and week plans, and the result of each change."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from rich.console import Console
from rich.markup import escape
from rich.table import Table

from .calendar import Moved, Outcome
from .config import Settings
from .model import LEVELS, State, Task, day_end, day_start, minutes_between
from .scheduler import round_up

SHORTEST_FREE = 15  # shorter gaps are just the space between tasks


@dataclass
class Row:
    start: datetime
    end: datetime
    text: str
    kind: str  # past | now | next | free | reminder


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


def day_rows(state: State, day: date, now: datetime, settings: Settings) -> list[Row]:
    """Everything on one day in order, including the free time."""
    opens, closes = day_start(day), day_end(day)
    rows = []
    for block in state.blocks:
        task = state.tasks[block.task_id]
        if block.state == "missed" or block.start >= closes or block.end <= opens:
            continue
        parts = [b for b in state.blocks_of(task.id) if b.state != "missed"]
        text = task.title
        if len(parts) > 1:
            text += f" (part {parts.index(block) + 1} of {len(parts)})"
        if task.deadline:
            text += f", due {task.deadline:%a %-d %b %-I:%M %p}"
        if "?" in _doubts(task):
            text += f" [{_doubts(task)}]"
        if block.end <= now:
            kind = "past"
        else:
            kind = "now" if block.start <= now else "next"
        rows.append(Row(block.start, block.end, text, kind))

    busy = sorted((r.start, r.end) for r in rows)
    for start, end in settings.windows(day):
        cursor = round_up(max(start, now)) if day == now.date() else start
        for busy_start, busy_end in [*busy, (end, end)]:
            gap_end = min(busy_start, end)
            if day >= now.date() and minutes_between(cursor, gap_end) >= SHORTEST_FREE:
                rows.append(Row(cursor, gap_end, "free", "free"))
            cursor = max(cursor, busy_end)

    for task in state.tasks.values():
        due = task.fixed_start
        if task.kind == "reminder" and task.status != "cancelled" and opens <= due < closes:
            rows.append(Row(due, due, f"Reminder: {task.title}", "reminder"))
    return sorted(rows, key=lambda r: (r.start, r.end))


def _doubts(task: Task) -> str:
    """The guesses Donna isn't sure of, such as "high demand?"."""
    words = {
        "priority": f"{LEVELS[task.priority]} priority?",
        "demand": f"{LEVELS[task.demand]} demand?",
        "splittable": "can be split?" if task.splittable else "can't be split?",
    }
    return ", ".join(words[guess] for guess in task.guesses if guess in words)


STYLES = {"past": "dim", "now": "bold green", "next": "", "free": "dim cyan", "reminder": "yellow"}


def show_day(console: Console, state: State, day: date, now: datetime, settings: Settings):
    console.print(f"\n[bold]{day_name(day, now.date())}[/bold]")
    rows = day_rows(state, day, now, settings)
    if not rows:
        console.print("  Nothing planned.")
        return
    table = Table(box=None, show_header=False, padding=(0, 2, 0, 0))
    table.add_column(width=1)
    table.add_column(no_wrap=True)
    table.add_column(justify="right", no_wrap=True)
    table.add_column()
    for row in rows:
        reminder = row.kind == "reminder"
        when = f"{row.start:%-I:%M %p}" if reminder else span(row.start, row.end)
        size = "" if reminder else length(minutes_between(row.start, row.end))
        marker = {"now": ">", "past": "-"}.get(row.kind, "")
        table.add_row(marker, when, size, escape(row.text), style=STYLES[row.kind])
    console.print(table)


def show_days(console, state: State, first: date, count: int, now: datetime, settings: Settings):
    for offset in range(count):
        show_day(console, state, first + timedelta(days=offset), now, settings)
    parked = [
        t
        for t in state.tasks.values()
        if t.status == "parked"
        and (not t.occurrence or first <= t.occurrence < first + timedelta(days=count))
    ]
    if parked:
        console.print("\n[bold]No slot yet[/bold]")
        for task in parked:
            day = f" on {task.occurrence:%a %-d %b}" if task.occurrence else ""
            due = f", due {task.deadline:%a %-d %b}" if task.deadline else ""
            console.print(f"  {escape(task.title)}{day} ({length(task.duration)}{due})")


def _when(blocks, today: date) -> str:
    if not blocks:
        return "no slot"
    return " and ".join(
        f"{day_name(b.start.date(), today)}, {span(b.start, b.end)}" for b in blocks
    )


def show_moves(console: Console, moved: list[Moved], now: datetime) -> None:
    for move in moved:
        after = [b for b in move.after if not b.interrupted]
        title = escape(move.task.title)
        if move.task.status in ("cancelled", "skipped"):
            console.print(f"  {title} is off the calendar.")
        elif not after:
            console.print(f"  {title} has no slot now.")
        else:
            console.print(f"  Moved {title} to {_when(after, now.date())}.")


def show_change(console: Console, verb: str, outcome: Outcome, now: datetime) -> None:
    task = outcome.task
    if task:
        title = f"[bold]{escape(task.title)}[/bold]"
        blocks = [b for b in outcome.state.blocks_of(task.id, "planned") if not b.interrupted]
        if task.kind == "reminder" and task.status == "active":
            due = task.fixed_start
            console.print(f"{verb} {title}: {day_name(due.date(), now.date())}, {due:%-I:%M %p}.")
        elif task.status == "active":
            console.print(f"{verb} {title}: {_when(blocks, now.date())}.")
        elif task.status == "parked":
            console.print(f"{verb} {title}, without a slot for now.")
        else:
            console.print(f"{verb} {title}.")
        if task.status == "active" and task.kind == "task":
            sure = [
                f"{LEVELS[getattr(task, name)]} {name}"
                for name in ("priority", "demand")
                if name not in task.guesses
            ]
            console.print(f"  {', '.join(sure + [d for d in [_doubts(task)] if d])}", style="dim")
    show_moves(console, outcome.moved, now)
    for note in outcome.notes:
        console.print(f"  {escape(note)}")
