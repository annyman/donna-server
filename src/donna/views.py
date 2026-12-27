"""What Donna prints: day and week plans, and the result of each change."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from rich import box
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from .calendar import Moved, Outcome
from .config import Settings
from .model import (
    HIGH,
    LEVELS,
    LOW,
    MEDIUM,
    Block,
    State,
    Task,
    day_end,
    day_start,
    minutes_between,
)
from .scheduler import round_up
from .timeline import Bar, colour, hours_around, short_time, show_timeline

SHORTEST_FREE = 15  # shorter gaps are just the space between tasks


@dataclass
class Row:
    start: datetime
    end: datetime
    kind: str  # past | now | next | free | reminder
    title: str = "Free"
    task: Task | None = None
    block: Block | None = None


def rounds(work: int, size: int) -> str:
    """The short sessions in a part, such as "6 x 20 min"."""
    count, rest = divmod(work, size)
    text = f"{count} x {size}" + (f" + {rest}" if rest else "")
    return f"{text} min"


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
        if task.status in ("cancelled", "skipped"):
            continue
        if block.state == "missed" or block.start >= closes or block.end <= opens:
            continue
        parts = [b for b in state.blocks_of(task.id) if b.state != "missed"]
        title = task.title
        if len(parts) > 1:
            title += f" (part {parts.index(block) + 1} of {len(parts)})"
        if block.end <= now:
            kind = "past"
        else:
            kind = "now" if block.start <= now else "next"
        rows.append(Row(block.start, block.end, kind, title, task, block))

    busy = sorted((r.start, r.end) for r in rows)
    for start, end in settings.windows(day):
        cursor = round_up(max(start, now)) if day == now.date() else start
        for busy_start, busy_end in [*busy, (end, end)]:
            gap_end = min(busy_start, end)
            if day >= now.date() and minutes_between(cursor, gap_end) >= SHORTEST_FREE:
                rows.append(Row(cursor, gap_end, "free"))
            cursor = max(cursor, busy_end)

    for task in state.tasks.values():
        due = task.fixed_start
        if task.kind == "reminder" and task.status != "cancelled" and opens <= due < closes:
            rows.append(Row(due, due, "reminder", f"Reminder: {task.title}"))
    return sorted(rows, key=lambda r: (r.start, r.end))


STYLES = {"past": "dim", "now": "bold", "next": "", "reminder": "yellow"}
LEVEL_COLOURS = {LOW: "green", MEDIUM: "yellow", HIGH: "red"}


def _level(task: Task, name: str, bright: bool = True) -> str:
    """A priority or load, with a "?" if Donna is guessing."""
    level = getattr(task, name)
    text = LEVELS[level].capitalize() + (" ?" if name in task.guesses else "")
    return f"[{LEVEL_COLOURS[level]}]{text}[/]" if bright else text


def show_day(console: Console, state: State, day: date, now: datetime, settings: Settings):
    """A table of the day's tasks, then the same tasks as coloured blocks on a time line."""
    rows = day_rows(state, day, now, settings)
    console.print(f"\n[bold]{day_name(day, now.date())}[/bold]")
    listed = [row for row in rows if row.kind != "free"]
    if not listed:
        console.print("  Nothing planned.")
        return
    _show_table(console, listed, settings)

    # A task split over the day keeps one number and colour.
    bars, numbers = [], _numbers(listed)
    for row in listed:
        if row.task:
            bars.append(Bar(row.start, row.end, numbers[row.task.id], row.task.title, row.kind))
    if not bars:
        return
    times = [moment for window in settings.windows(day) for moment in window]
    if day == now.date():
        # Skip the part of today that has passed, unless something happened in it.
        times = [moment for moment in times if moment > now] + [now]
    times += [moment for row in listed for moment in (row.start, row.end)]
    opens, closes = hours_around(
        [min(max(moment, day_start(day)), day_end(day)) for moment in times], day_end(day)
    )
    console.print()
    show_timeline(
        console,
        bars,
        free=[(row.start, row.end) for row in rows if row.kind == "free"],
        reminders=[row.start for row in listed if row.kind == "reminder"],
        opens=opens,
        closes=closes,
        now=now if day == now.date() else None,
    )


class Screen:
    """Where Donna's answers go: here, the terminal. The server has one that collects them."""

    def __init__(self, console: Console):
        self.console = console

    def print(self, text: str, style: str | None = None) -> None:
        self.console.print(text, style=style)

    def thinking(self):
        return self.console.status("Thinking...")

    def undo_hint(self) -> None:
        self.print('  To take this back: donna "undo"', style="dim")

    def changed(self, ids: list[int]) -> None:
        """The tasks a change was about."""

    def show_day(self, state: State, day: date, now: datetime, settings: Settings) -> None:
        show_day(self.console, state, day, now, settings)

    def show_days(self, state: State, first: date, count: int, now: datetime, settings: Settings):
        show_days(self.console, state, first, count, now, settings)


def _numbers(rows: list[Row]) -> dict[int, int]:
    ids = dict.fromkeys(row.task.id for row in rows if row.task)
    return {task_id: number for number, task_id in enumerate(ids, 1)}


def _show_table(console: Console, rows: list[Row], settings: Settings) -> None:
    numbers = _numbers(rows)
    has_deadlines = any(row.task and row.task.deadline for row in rows)
    # The times already show how long a task is, so its length is the first column to lose.
    room = console.width - 62 - 18 * has_deadlines
    has_rounds = any(row.block and row.block.work for row in rows) and room >= 13
    has_length = room >= 9 + 13 * has_rounds
    table = Table(box=box.ROUNDED, header_style="bold", border_style="bright_black")
    table.add_column("#", justify="right", no_wrap=True)
    table.add_column("Time", no_wrap=True)
    if has_length:
        table.add_column("Length", justify="right", no_wrap=True)
    if has_rounds:
        table.add_column("Rounds", no_wrap=True)
    table.add_column("Task", min_width=8, overflow="fold")
    table.add_column("Priority", no_wrap=True)
    table.add_column("Load", no_wrap=True)
    if has_deadlines:
        table.add_column("Due", no_wrap=True)
    for row in rows:
        task = row.task
        bright = row.kind != "past"
        title = escape(row.title)
        if task and bright:
            title = f"[{colour(numbers[task.id])}]{title}[/]"
        minutes = minutes_between(row.start, row.end)
        cells = [
            str(numbers[task.id]) if task else "",
            span(row.start, row.end) if minutes else f"{row.start:%-I:%M %p}",
        ]
        if has_length:
            cells.append(length(minutes) if minutes else "")
        if has_rounds:
            work = row.block.work if row.block else None
            cells.append(rounds(work, settings.round_minutes) if work else "")
        cells.append(title)
        rated = task and task.kind == "task"
        cells += [_level(task, n, bright) if rated else "" for n in ("priority", "demand")]
        if has_deadlines:
            due = task and task.deadline
            cells.append(f"{due:%a %-d %b} {short_time(due)}" if due else "")
        table.add_row(*cells, style=STYLES[row.kind])
    console.print(table)


def without_slot(state: State, first: date, count: int) -> list[Task]:
    """Tasks that found no room, leaving out repeats on other days."""
    return [
        t
        for t in state.tasks.values()
        if t.status in ("parked", "waiting")
        and (not t.occurrence or first <= t.occurrence < first + timedelta(days=count))
    ]


def show_days(console, state: State, first: date, count: int, now: datetime, settings: Settings):
    for offset in range(count):
        show_day(console, state, first + timedelta(days=offset), now, settings)
    if parked := without_slot(state, first, count):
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


def show_moves(screen, moved: list[Moved], now: datetime) -> None:
    for move in moved:
        after = move.after
        title = escape(move.task.title)
        if move.task.status in ("cancelled", "skipped"):
            screen.print(f"  {title} is off the calendar.")
        elif not after:
            screen.print(f"  {title} has no slot now.")
        else:
            screen.print(f"  Moved {title} to {_when(after, now.date())}.")


def show_change(screen, verb: str, outcome: Outcome, now: datetime) -> None:
    task = outcome.task
    if task:
        title = f"[bold]{escape(task.title)}[/bold]"
        blocks = outcome.state.blocks_of(task.id, "planned")
        if task.kind == "reminder" and task.status == "active":
            due = task.fixed_start
            screen.print(f"{verb} {title}: {day_name(due.date(), now.date())}, {due:%-I:%M %p}.")
        elif task.status == "active":
            screen.print(f"{verb} {title}: {_when(blocks, now.date())}.")
        elif task.status in ("parked", "waiting"):
            screen.print(f"{verb} {title}, without a slot for now.")
        else:
            screen.print(f"{verb} {title}.")
        if task.status == "active" and task.kind == "task":
            facts = [f"Priority: {_level(task, 'priority')}", f"Load: {_level(task, 'demand')}"]
            if task.fixed_start:
                facts.append("Fixed")
            else:
                facts.append("Pre-emptive" if task.splittable else "Can move, but not split")
            screen.print("  " + "   ".join(facts))
    for note in outcome.notes:
        screen.print(f"  {escape(note)}")
