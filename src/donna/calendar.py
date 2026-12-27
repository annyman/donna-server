"""What the user can do to the calendar: add, change, cancel, report, and keep it current."""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from typing import Protocol

from .config import Settings
from .model import (
    LOW,
    Block,
    DayEnd,
    Series,
    State,
    Task,
    day_end,
    day_start,
    minutes_between,
)
from .scheduler import (
    cut,
    events,
    in_pool,
    lay_break,
    limit_of,
    rebuild,
    under_way,
)

log = logging.getLogger(__name__)

REPEAT_AHEAD = 28  # days of repeating tasks kept on the calendar
MISSES_BEFORE_ASKING = 3
OPEN_BREAK_AHEAD = timedelta(minutes=10)  # how far an open break reaches past now


class Problem(Exception):
    """Something the user needs to hear. Nothing was changed."""


@dataclass
class Option:
    """One way out of a clash. Without a state, it changes nothing."""

    label: str
    state: State | None


class Asker(Protocol):
    def ask(self, question: str) -> str | None: ...

    def choose(self, question: str, options: list[str]) -> int | None:
        """Pick an option by index. The first is the suggested one. None means no answer."""


@dataclass
class Change:
    """New values for a task. None leaves a value alone."""

    title: str | None = None
    day: date | None = None
    start: time | None = None
    after: time | None = None
    before: time | None = None
    duration: int | None = None
    extra: int | None = None
    deadline: datetime | None = None
    priority: int | None = None
    demand: int | None = None
    splittable: bool | None = None
    max_part: int | None = None
    movable: bool | None = None
    days: list[int] | None = None  # for a whole series
    until: date | None = None

    def is_empty(self) -> bool:
        return all(value is None for value in vars(self).values())


@dataclass
class Moved:
    task: Task
    before: list[Block]
    after: list[Block]

    @property
    def changed_day(self) -> bool:
        """Whether any of it went to another day, rather than another time that day."""
        return {b.start.date() for b in self.before} != {b.start.date() for b in self.after}


@dataclass
class Outcome:
    state: State
    task: Task | None = None
    moved: list[Moved] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    cleared: list[str] = field(default_factory=list)  # titles


def refresh(state: State, now: datetime, settings: Settings) -> list[str]:
    """Bring the calendar up to date: past blocks count as done, and repeats are filled in."""
    settings = settings.on(state)
    away = _extend_open_break(state, now, settings)
    for block in state.blocks:
        if block.state == "planned" and (block.end <= now or block.interrupted):
            block.state, block.credit = "done", block.effort
            state.tasks[block.task_id].resume = False
    if current := under_way(state, now):
        state.tasks[current.task_id].resume = False
    for task in state.tasks.values():
        if task.pool_since is None and in_pool(task):
            started = task.not_before.date() if task.not_before else now.date()
            task.pool_since = max(started, now.date())
        if task.status == "waiting" and task.series_id and task.not_after <= now:
            task.status = "skipped"  # its day is over
        if task.status != "active":
            continue
        if task.kind == "reminder":
            if task.fixed_start <= now:
                task.status = "done"
        elif task.kind == "break":
            if not task.open and task.fixed_start + timedelta(minutes=task.duration) <= now:
                task.status = "done"
        elif state.remaining(task) <= 0:
            task.status, task.urgent, task.resume = "done", False, False
    last = now.date() + timedelta(days=REPEAT_AHEAD)
    notes, added = _fill_repeats(state, now.date(), last, now, settings)
    if added or away:
        # New repeats are far off, so everything before them can stay where it is.
        first = min((t.occurrence for t in added), default=now.date())
        before = _waiting(state)
        rebuild(state, now, settings, keep_until=now if away else max(now, day_start(first)))
        notes += _no_room(state, before)
    return notes


def _waiting(state: State) -> set[int]:
    return {t.id for t in state.tasks.values() if t.status == "waiting"}


def _no_room(state: State, before: set[int]) -> list[str]:
    """A note for each routine that has just lost its place."""
    tasks = [state.tasks[i] for i in sorted(_waiting(state) - before)]
    return [f"No room for {t.title} on {t.occurrence:%a %-d %b}." for t in tasks if t.occurrence]


def _extend_open_break(state: State, now: datetime, settings: Settings) -> bool:
    """While the user is away, nothing gets done, so everything waits until they're back."""
    task = open_break(state)
    if task is None:
        return False
    began = task.fixed_start
    end = now + OPEN_BREAK_AHEAD
    if began.date() < now.date():  # they never said they were back
        end = max(settings.end_of_hours(began.date()), began + timedelta(minutes=5))
        task.open = False
    known = began + timedelta(minutes=task.duration)
    if end <= known and task.open:
        return False
    _unwind(state, began, min(end, now), now, settings)
    task.duration = max(minutes_between(began, end), 1)
    if not task.open and end <= now:
        lay_break(state, task, now)
    return True


def open_break(state: State) -> Task | None:
    return next((t for t in state.tasks.values() if t.open and t.status == "active"), None)


def _unwind(
    state: State, since: datetime, until: datetime, now: datetime, settings: Settings, keep=()
) -> int:
    """Take back pool work assumed done between two times. Returns the minutes taken back."""
    lost = 0
    for block in list(state.blocks):
        task = state.tasks[block.task_id]
        if task.kind != "task" or task.fixed_start or task.id in keep or block.state == "missed":
            continue
        if task.confirmed or block.start >= min(until, now) or block.end <= since:
            continue
        if task.status in ("cancelled", "skipped", "parked"):  # it only gives up the time
            state.blocks.remove(block)
            if block.start < since:
                state.blocks.append(replace(block, end=since, credit=0, work=None))
            continue
        before = block.effort if block.state == "planned" else block.credit
        done = 0
        if block.start < since:
            done = cut(state, block, since, settings)
            task.resume = task.resume or block.effort > done > 0
        else:
            state.blocks.remove(block)
            state.blocks.append(
                replace(block, end=min(block.end, now), state="missed", credit=0, work=None)
            )
        lost += before - done
        if before > done:
            task.status = "active"
    return lost


def with_later_repeats(
    state: State, first: date, last: date, now: datetime, settings: Settings
) -> State:
    """The calendar with repeats filled in on these days too, for looking beyond REPEAT_AHEAD.

    It is a copy to show, not to save: repeats that far off are planned when they get closer.
    """
    first = max(first, now.date() + timedelta(days=REPEAT_AHEAD + 1))
    if last < first:
        return state
    state, settings = _copy(state), settings.on(state)
    if _fill_repeats(state, first, last, now, settings)[1]:
        rebuild(state, now, settings, keep_until=day_start(first))
    return state


def _fill_repeats(
    state: State, first: date, last: date, now: datetime, settings: Settings
) -> tuple[list[str], list[Task]]:
    """Add the repeats missing from these days. Those without a time still need a slot."""
    known = {(t.series_id, t.occurrence) for t in state.tasks.values() if t.series_id}
    added, notes = [], []
    for series in state.series.values():
        if not series.active:
            continue
        for offset in range((last - first).days + 1):
            day = first + timedelta(days=offset)
            wanted = (
                day.weekday() in series.days
                and day >= series.start_date
                and (series.until is None or day <= series.until)
                and (series.id, day) not in known
            )
            if wanted and (task := _occurrence(state, series, day, now, settings)):
                state.tasks[task.id] = task
                added.append(task)
    for task in sorted(added, key=lambda t: (t.occurrence, t.id)):
        if task.kind != "task" or not task.fixed_start:
            continue
        if others := _overlapping(state, task, now):
            task.status = "skipped"
            notes.append(
                f"Skipped {task.title} on {task.occurrence:%a %-d %b}:"
                f" {others[0].title} is already then."
            )
        else:
            end = task.fixed_start + timedelta(minutes=task.duration)
            state.blocks.append(Block(task.id, task.fixed_start, end))
    return notes, added


def _overlapping(state: State, task: Task, now: datetime) -> list[Task]:
    """What a fixed event collides with that can't simply make way for it."""
    end = task.fixed_start + timedelta(minutes=state.remaining(task))
    current = under_way(state, now)
    found = {}
    for block in state.blocks:
        other = state.tasks[block.task_id]
        if other.id == task.id or block.state != "planned" or other.kind != "task":
            continue
        if other.status not in ("active", "waiting"):
            continue
        firm = other.fixed_start or (block is current and not other.splittable)
        if firm and block.start < end and task.fixed_start < block.end:
            found[other.id] = other
    return list(found.values())


def _occurrence(state, series: Series, day: date, now, settings: Settings) -> Task | None:
    task = Task(
        id=state.next_task_id(),
        title=series.title,
        kind=series.kind,
        duration=series.duration,
        priority=series.priority,
        demand=series.demand,
        splittable=series.splittable,
        guesses=list(series.guesses),
        max_chunk=series.max_chunk,
        series_id=series.id,
        occurrence=day,
        pool_since=day,
    )
    if series.start:
        task.fixed_start = datetime.combine(day, series.start)
        return task if task.fixed_start >= now else None
    task.after, task.before = series.after, series.before
    task.not_before, task.not_after = day_start(day), day_end(day)
    closes = settings.end_of_hours(day)
    if series.before:
        closes = min(closes, datetime.combine(day, series.before))
    if closes <= now + timedelta(minutes=task.duration):
        return None  # too late to start today
    return task


def _copy(state: State) -> State:
    return copy.deepcopy(state)


class Calendar:
    """Works on a copy, so an abandoned change leaves no trace."""

    def __init__(self, state: State, now: datetime, settings: Settings, asker: Asker):
        self.original = state
        self.state = _copy(state)
        self.now = now
        self.settings = settings.on(state)
        self.asker = asker

    def _soon(self) -> datetime:
        return self.now + timedelta(minutes=self.settings.settled_minutes)

    # Adding

    def add(self, task: Task, urgent: bool = False) -> Outcome | None:
        """Place a new task. None means the user chose not to add it."""
        start = task.fixed_start or task.wanted
        if start and start < self.now:
            raise Problem(f"{start:%a %-d %b %-I:%M %p} has already passed.")
        task.id = self.state.next_task_id()
        first = task.not_before or task.wanted or self.now
        first = first.date()
        task.pool_since = max(first, self.now.date())
        self.state.tasks[task.id] = task
        if urgent and not task.fixed_start:
            task.urgent = True
            current = under_way(self.state, self.now)
            if current and self.state.tasks[current.task_id].splittable:
                self._stop_current()
        return self._settle(task.id)

    def add_series(self, series: Series) -> Outcome | None:
        series.id = self.state.next_series_id()
        self.state.series[series.id] = series
        notes = refresh(self.state, self.now, self.settings)
        new = [t for t in self.state.tasks.values() if t.series_id == series.id]
        if not new:
            raise Problem("That repeat has no days left to happen on.")
        # Today and the days after are open to a new routine too.
        rebuild(self.state, self.now, self.settings, keep_until=self._soon())
        placed = [t for t in new if self.state.tasks[t.id].status == "active"]
        missing = [t for t in new if self.state.tasks[t.id].status != "active"]
        notes = [n for n in notes if n.startswith("Skipped")]
        notes += [
            f"No room for {t.title} on {t.occurrence:%a %-d %b}."
            for t in missing
            if t.status == "waiting"
        ]
        if not placed:
            raise Problem(" ".join(notes[:3]))
        if missing:
            for note in notes[:5]:
                self._say(note)
            if len(notes) > 5:
                self._say(f"...and {len(notes) - 5} more like that.")
            question = f"{series.title} doesn't fit on {len(missing)} of the next {len(new)} days."
            if self.asker.choose(question, ["Add it on the other days", "Don't add it"]) != 0:
                return None
        return self._outcome(placed[0].id)

    def _say(self, text: str) -> None:
        say: Callable | None = getattr(self.asker, "say", None)
        if say:
            say(text)

    # Changing

    def change(self, task_id: int, change: Change) -> Outcome | None:
        if change.is_empty():
            raise Problem("I couldn't tell what to change. Try saying the new time or value.")
        task = self.state.tasks[task_id]
        if task.status == "done" and not change.extra:
            raise Problem(f"{task.title} is already over. If you didn't do it, say you missed it.")
        was_fixed = task.fixed_start is not None
        current = under_way(self.state, self.now)
        if current and current.task_id == task_id and (change.duration or 0) > task.duration:
            # Making it longer while doing it is the same as needing more time.
            extra = change.duration - task.duration + (change.extra or 0)
            change = replace(change, duration=None, extra=extra)
        if change.title:
            task.title = change.title
        for name in ("priority", "demand", "splittable"):
            value = getattr(change, name)
            if value is not None:
                setattr(task, name, value)
                task.guesses = [g for g in task.guesses if g != name]
        if change.max_part:
            task.max_chunk, task.splittable = change.max_part, True
        if change.duration:
            task.duration = change.duration
        if change.deadline:
            task.deadline = change.deadline

        if task.kind == "reminder":
            self._move_reminder(task, change)
            return self._outcome(task_id)
        if task.kind == "break":
            if change.extra:
                task.duration += change.extra
            return self._replan(task_id)

        if any((change.day, change.start, change.after, change.before)):
            self._retime(task, change)
            self._drop_planned(task_id)
        elif change.duration and task.fixed_start:
            self._drop_planned(task_id)
        elif change.max_part or change.duration or change.extra or change.splittable is not None:
            # Parts that haven't started may have the wrong shape now.
            self.state.blocks = [
                b
                for b in self.state.blocks
                if b.task_id != task_id or b.state != "planned" or b.start < self.now
            ]
        if change.movable and task.fixed_start:
            if was_fixed and any(b.start < self.now for b in self.state.blocks_of(task_id)):
                raise Problem(f"{task.title} has already started, so it stays where it is.")
            self._free_to_move(self.state, task_id)
        if change.duration and self.state.remaining(task) <= 0:
            return self.done(task_id)
        if change.extra:
            self._run_over(task, change.extra)
        if task.status in ("done", "parked", "waiting"):
            task.status, task.confirmed = "active", False
        return self._settle(task_id)

    def edit(self, task_id: int, new: Task, retimed: bool) -> Outcome | None:
        """Give a task all of another's values, as when a form is saved.

        `retimed` says whether its times are new. If not, they're left alone.
        """
        task = self.state.tasks[task_id]
        if task.kind != new.kind:
            raise Problem("A task can't become a reminder, or the reverse. Add a new one instead.")
        if task.status == "done":
            raise Problem(f"{task.title} is already over. If you didn't do it, say you missed it.")
        now_on = any(b.start < self.now < b.end for b in self.state.blocks_of(task_id, "planned"))
        if retimed:
            if now_on:
                raise Problem(f"{task.title} has already started, so its time can't change.")
            start = new.fixed_start or new.wanted
            if start and start < self.now:
                raise Problem(f"{start:%a %-d %b %-I:%M %p} has already passed.")
            for name in ("fixed_start", "wanted", "after", "before", "not_before", "not_after"):
                setattr(task, name, getattr(new, name))
            first = task.not_before or task.wanted or self.now
            task.pool_since = max(first.date(), self.now.date())
        for name in ("title", "priority", "demand", "splittable", "max_chunk", "deadline"):
            setattr(task, name, getattr(new, name))
        task.guesses = list(new.guesses)
        if task.kind == "reminder":
            task.status = "active"
            return self._outcome(task_id)
        extra = new.duration - task.duration
        if now_on and extra > 0:
            self._run_over(task, extra)
        else:
            task.duration = new.duration
            if self.state.remaining(task) <= 0:
                return self.done(task_id)
        if task.fixed_start or not now_on:
            self._drop_planned(task_id)
        task.status, task.confirmed = "active", False
        return self._settle(task_id)

    def edit_series(self, series_id: int, new: Series) -> Outcome:
        """Give a routine all of another's values, from its next day on."""
        series = self.state.series[series_id]
        kept = {"id": series.id, "start_date": series.start_date, "active": series.active}
        self.state.series[series_id] = replace(new, **kept)
        return self._refill(series_id)

    def pin(self, task_id: int) -> Outcome | None:
        """Fix a pool task at the time it has now."""
        task = self.state.tasks[task_id]
        planned = self.state.blocks_of(task_id, "planned")
        if task.kind != "task" or task.fixed_start:
            raise Problem(f"{task.title} is already fixed.")
        if not planned:
            raise Problem(f"{task.title} has no time to fix it at yet.")
        if planned[0].start < self.now:
            raise Problem(f"{task.title} has already started, so it stays where it is.")
        task.fixed_start, task.wanted, task.status = planned[0].start, None, "active"
        self._drop_planned(task_id)
        return self._settle(task_id)

    def _run_over(self, task: Task, minutes: int) -> None:
        """The user needs longer. Carry straight on if it's under way, or as soon as possible."""
        task.duration += minutes
        if task.fixed_start:
            if task.status == "done":  # it's over, so the rest is ordinary work
                task.fixed_start, task.resume = None, True
                if task.series_id:
                    task.not_before = day_start(task.occurrence)
                    task.not_after = day_end(task.occurrence)
            else:
                self._drop_planned(task.id)
            return
        current = under_way(self.state, self.now)
        if current is None or current.task_id != task.id:
            task.resume = any(b.credit for b in self.state.blocks_of(task.id))
            return
        effort = current.effort + minutes
        length = self.settings.with_rests(effort) if current.work else effort
        end = current.start + timedelta(minutes=length)
        blocked = any(b.start < end and b.end > current.start for b in events(self.state))
        closes = self.settings.end_of_hours(self.now.date())
        if not blocked and end <= max(closes, current.end):
            current.end = end
            if current.work:
                current.work = effort
        elif not task.splittable:
            raise Problem(
                f"{task.title} can't run longer without passing your available hours"
                " or something fixed."
            )

    def _move_reminder(self, task: Task, change: Change) -> None:
        moment = datetime.combine(
            change.day or task.fixed_start.date(), change.start or task.fixed_start.time()
        )
        if moment != task.fixed_start:
            if moment < self.now:
                raise Problem(f"{moment:%a %-d %b %-I:%M %p} has already passed.")
            task.fixed_start, task.status = moment, "active"

    def _retime(self, task: Task, change: Change) -> None:
        planned = self.state.blocks_of(task.id, "planned")
        current = task.fixed_start or (planned[0].start if planned else task.not_before)
        day = change.day or (current.date() if current else self.now.date())
        task.wanted = None
        if change.start or (task.fixed_start and not (change.after or change.before)):
            moment = datetime.combine(day, change.start or task.fixed_start.time())
            if moment < self.now:
                raise Problem(f"{moment:%a %-d %b %-I:%M %p} has already passed.")
            task.fixed_start, task.not_before, task.not_after = moment, None, None
            task.after = task.before = None
            return
        if change.after or change.before:
            task.after, task.before = change.after, change.before
        if change.day or task.fixed_start or task.not_after:
            task.not_before, task.not_after = day_start(day), day_end(day)
            closes = datetime.combine(day, task.before) if task.before else day_end(day)
            if closes <= self.now:
                raise Problem(f"{day:%a %-d %b} has already passed.")
            if change.day and task.deadline and task.not_before >= task.deadline:
                task.deadline = None  # they moved it past the old deadline on purpose
            task.pool_since = max(day, self.now.date())
        task.fixed_start = None

    def change_series(self, series_id: int, change: Change) -> Outcome | None:
        """Change every occurrence from now on."""
        if change.is_empty():
            raise Problem("I couldn't tell what to change. Try saying the new time or value.")
        series = self.state.series[series_id]
        for name in ("title", "days", "until", "duration", "start", "after", "before"):
            value = getattr(change, name)
            if value is not None:
                setattr(series, name, value)
        for name in ("priority", "demand", "splittable"):
            value = getattr(change, name)
            if value is not None:
                setattr(series, name, value)
                series.guesses = [g for g in series.guesses if g != name]
        if change.max_part:
            series.max_chunk, series.splittable = change.max_part, True
        if change.extra:
            series.duration += change.extra
        if change.after or change.before:
            series.start = None
        elif change.start:
            series.after = series.before = None
        if change.movable and series.start:
            series.after, series.start = series.start, None
        if change.day and not change.days:
            series.days = [change.day.weekday()]
        return self._refill(series_id)

    def _refill(self, series_id: int) -> Outcome:
        """Put a changed routine's upcoming days back on the calendar."""
        self._remove_upcoming(series_id)
        notes = refresh(self.state, self.now, self.settings)
        rebuild(self.state, self.now, self.settings, keep_until=self._soon())
        upcoming = [
            t
            for t in self.state.tasks.values()
            if t.series_id == series_id and t.status in ("active", "waiting")
        ]
        if not upcoming:
            raise Problem("That would leave no upcoming days.")
        first = min(upcoming, key=lambda t: (t.status != "active", t.occurrence))
        outcome = self._outcome(first.id)
        outcome.notes += [n for n in notes if n.startswith("Skipped")]
        return outcome

    def _remove_upcoming(self, series_id: int) -> None:
        """Forget occurrences that haven't started. Skipped and finished ones stay on record."""
        gone = set()
        for task in self.state.tasks.values():
            if task.series_id != series_id or task.status not in ("active", "waiting", "parked"):
                continue
            blocks = self.state.blocks_of(task.id)
            if not any(b.start < self.now for b in blocks):
                gone.add(task.id)
        self.state.tasks = {i: t for i, t in self.state.tasks.items() if i not in gone}
        self.state.blocks = [b for b in self.state.blocks if b.task_id not in gone]

    def cancel(self, task_id: int) -> Outcome:
        self.state.tasks[task_id].status = "cancelled"
        self._drop_planned(task_id)
        return self._replan(task_id)

    def clear(self, start: datetime, end: datetime, keep=(), under_way=False) -> Outcome:
        """Cancel everything that starts between two times, and what is on now if asked to.

        Work on a long task that is planned outside these times stays.
        """
        cleared = {}
        for block in list(self.state.blocks):
            task = self.state.tasks[block.task_id]
            starts = start <= block.start < end or (under_way and block.start < self.now)
            if block.state != "planned" or not starts or task.id in keep or task.kind == "break":
                continue
            cleared[task.id] = task
            if task.fixed_start:
                self._drop_planned(task.id)
                continue
            effort = block.effort
            if block.start < self.now:
                effort -= cut(self.state, block, self.now, self.settings)
            else:
                self.state.blocks.remove(block)
            task.duration -= effort
        for task in self.state.tasks.values():
            due = task.fixed_start
            if task.kind == "reminder" and task.status == "active" and task.id not in keep:
                if start <= due < end:
                    cleared[task.id] = task
        if not cleared:
            raise Problem("There's nothing to clear then.")
        for task in cleared.values():
            if task.fixed_start or self.state.remaining(task) <= 0:
                worked = any(b.credit for b in self.state.blocks_of(task.id))
                task.status = "done" if worked else "cancelled"
        outcome = self._replan(None)
        outcome.cleared = sorted({task.title for task in cleared.values()})
        return outcome

    def cancel_series(self, series_id: int) -> Outcome:
        self.state.series[series_id].active = False
        self._remove_upcoming(series_id)
        return self._replan(None)

    # Reporting

    def done(self, task_id: int) -> Outcome:
        task = self.state.tasks[task_id]
        for block in self.state.blocks_of(task_id, "planned"):
            if block.start < self.now:
                cut(self.state, block, self.now, self.settings)
        self._drop_planned(task_id)
        task.status, task.urgent, task.resume = "done", False, False
        task.confirmed = True
        return self._replan(task_id, settled=False)

    def missed(
        self, task_id: int, fraction: float = 0, remaining: int | None = None
    ) -> Outcome | None:
        """The user didn't do it, or did only part. What's left goes back in the pool.

        A fixed event can't move, so what's left of it is dropped unless the user wants it back.
        """
        task = self.state.tasks[task_id]
        started = [
            b for b in self.state.blocks_of(task_id) if b.start < self.now and b.state != "missed"
        ]
        if not started:
            raise Problem(f"{task.title} hasn't started yet.")
        last = started[-1]
        last.end = min(last.end, self.now)
        last.state, last.credit, last.work = "missed", 0, None

        if task.series_id:
            task.status = "skipped"
            self._drop_planned(task_id)
            return self._replan(task_id)

        if remaining is None:
            others = self.state.remaining(task)
            left = round(task.duration * (1 - fraction)) if fraction else others
        else:
            left = remaining
        if left <= 0:
            return self.done(task_id)
        done_so_far = sum(b.credit for b in self.state.blocks_of(task_id))
        if fraction or remaining is not None:
            last.credit = max(0, task.duration - left - done_so_far)
            task.duration = done_so_far + last.credit + left
        else:
            task.misses += 1

        self._drop_planned(task_id)
        if task.fixed_start:
            question = (
                f"{task.title} was fixed at {task.fixed_start:%-I:%M %p}, so I won't move it."
            )
            choices = ["Leave it", "Make it pre-emptive and find it another time"]
            picked = self.asker.choose(question, choices)
            if picked is None:
                return None
            if picked == 0:
                task.status = "done" if last.credit or done_so_far else "skipped"
                return self._replan(task_id)
        task.status, task.confirmed = "active", False
        task.fixed_start = task.not_before = task.not_after = task.wanted = None
        if task.misses >= MISSES_BEFORE_ASKING and not self._rethink(task):
            return self.cancel(task_id)
        outcome = self._replan(task_id)
        if task.deadline and task.deadline <= self.now:
            outcome.notes.append("Its deadline has passed, so I gave it the next good slot.")
        return outcome

    def _rethink(self, task: Task) -> bool:
        """After several misses, ask what would help. False means drop the task."""
        left = self.state.remaining(task)
        shortest = self.settings.shortest_part_minutes
        half = max(shortest, left // 2)
        options = {}
        if left >= 2 * shortest:
            options[f"Shrink it to {half} minutes"] = "shrink"
            options["Split it into short pieces"] = "split"
        options["Keep it as it is"] = "keep"
        options["Drop it"] = "drop"
        question = f"{task.title} keeps not happening, which usually means it's the wrong size."
        picked = self.asker.choose(question, list(options))
        task.misses = 0
        choice = "keep" if picked is None else list(options.values())[picked]
        if choice == "shrink":
            task.duration -= left - half
        elif choice == "split":
            task.splittable, task.max_chunk = True, shortest
        return choice != "drop"

    def _drop_planned(self, task_id: int) -> None:
        self.state.blocks = [
            b for b in self.state.blocks if b.task_id != task_id or b.state != "planned"
        ]

    # Interruptions

    def _stop_current(self) -> Task | None:
        """Pause the pool task under way. What was done counts, and the rest goes on next."""
        block = under_way(self.state, self.now)
        if block is None:
            return None
        task = self.state.tasks[block.task_id]
        cut(self.state, block, self.now, self.settings)
        if self.state.remaining(task) <= 0:
            task.status = "done"
        else:
            task.resume = True
        return task

    def pause(self, title: str, minutes: int | None) -> Outcome:
        """Stop now for this long, or until the user says they're back."""
        if (away := open_break(self.state)) is not None:
            self._end_break(away)
        for task in self.state.tasks.values():
            if task.kind == "break" and task.status == "active":
                self._end_break(task)
        self._stop_current()
        length = minutes or int(OPEN_BREAK_AHEAD.total_seconds() // 60)
        task = Task(
            self.state.next_task_id(),
            title,
            kind="break",
            duration=length,
            demand=LOW,
            splittable=False,
            fixed_start=self.now,
            open=minutes is None,
        )
        self.state.tasks[task.id] = task
        end = self.now + timedelta(minutes=length)
        overlapped = [b for b in events(self.state) if b.start < end and b.end > self.now]
        outcome = self._replan(task.id, settled=False)
        for block in sorted(overlapped, key=lambda b: b.start):
            event = self.state.tasks[block.task_id].title
            if block.start <= self.now:
                outcome.notes.append(f"{event} is on until {block.end:%-I:%M %p} and stays put.")
            else:
                outcome.notes.append(
                    f"{title} runs into {event} at {block.start:%-I:%M %p}, which stays put."
                )
        return outcome

    def _end_break(self, task: Task) -> None:
        task.duration = max(minutes_between(task.fixed_start, self.now), 0)
        task.open = False
        lay_break(self.state, task, self.now)
        task.status = "done" if task.duration else "cancelled"

    def back(self) -> Outcome:
        """The user is back from a break, on time, early or late."""
        breaks = [
            t
            for t in self.state.tasks.values()
            if t.kind == "break"
            and t.status in ("active", "done")
            and t.fixed_start.date() == self.now.date()
        ]
        if not breaks:
            raise Problem(
                "Welcome back! I didn't know you were away. If you lost some time,"
                ' tell me since when, like "i did nothing since 3".'
            )
        task = max(breaks, key=lambda t: t.fixed_start)
        ended = task.fixed_start + timedelta(minutes=task.duration)
        if task.status == "done":
            # Anything they reported finishing since then shows they were here until that point.
            seen = [
                b.end
                for b in self.state.blocks
                if self.state.tasks[b.task_id].confirmed and b.state == "done" and b.end > ended
            ]
            since = max([ended, *seen])
            trial = _copy(self.state)
            if _unwind(trial, since, self.now, self.now, self.settings):
                question = f"What about the time since {since:%-I:%M %p}?"
                options = [
                    "I was away, so put that work back in the plan",
                    "I did what was planned",
                ]
                if self.asker.choose(question, options) != 0:
                    return self._outcome(None)
                _unwind(self.state, since, self.now, self.now, self.settings)
                if since == ended:
                    self._end_break(task)
        else:
            self._end_break(task)
        return self._replan(None, settled=False)

    def lose_time(self, since: datetime, keep: Task | None = None) -> Outcome:
        """Put pool work planned since then back, because it didn't happen."""
        kept = (keep.id,) if keep else ()
        lost = _unwind(self.state, since, self.now, self.now, self.settings, keep=kept)
        if not lost:
            raise Problem(f"No pool tasks were planned since {since:%-I:%M %p}.")
        return self._replan(None, settled=False)

    def work_until(self, end: datetime) -> Outcome:
        """Let the pool use one day until another time than usual."""
        day = (end - timedelta(minutes=1)).date()  # midnight belongs to the day it ends
        self.state.ends[day] = DayEnd(day, end)
        self.settings = self.settings.on(self.state)
        return self._replan(None, settled=False)

    # Finishing up

    def _replan(self, subject: int | None, settled: bool = True) -> Outcome:
        """Lay the pool out again without asking anything, and say what no longer fits."""
        before = _copy(self.original)
        late = rebuild(before, self.now, self.settings, keep_until=self._soon()).late
        waiting = _waiting(self.original)
        keep_until = self._soon() if settled else self.now
        result = rebuild(self.state, self.now, self.settings, keep_until=keep_until)
        outcome = self._outcome(subject)
        for task_id in sorted(result.late - late):
            task = self.state.tasks[task_id]
            limit = limit_of(task, self.now)
            outcome.notes.append(f"{task.title} no longer fits {_by(task, limit)}.")
        outcome.notes += _no_room(self.state, waiting)
        return outcome

    def _settle(self, subject: int) -> Outcome | None:
        """Lay the pool out again, putting each new clash to the user until none are left."""
        is_new = subject not in self.original.tasks
        never = Option("Don't add it" if is_new else "Leave things as they were", None)
        while self.state.tasks[subject].fixed_start:
            task = self.state.tasks[subject]
            others = _overlapping(self.state, task, self.now)
            if task.status != "active" or not others:
                break
            names = " and ".join(sorted({t.title for t in others}))
            question = f"{task.title} overlaps {names}."
            if not self._choose(question, [*self._fixed_ways_out(task, others, names), never]):
                return None

        # Something urgent, or not quite finished, pushes back even what was about to start.
        first = self.state.tasks[subject].urgent or self.state.tasks[subject].resume
        settled = self.now if first else self._soon()
        before = _copy(self.original)
        accepted = rebuild(before, self.now, self.settings, keep_until=self._soon()).late
        while True:
            trial = _copy(self.state)
            result = rebuild(trial, self.now, self.settings, keep_until=settled)
            late = sorted(result.late - accepted, key=lambda i: (i != subject, i))
            if not late:
                break
            task = self.state.tasks[late[0]]
            question = f"There isn't room for {task.title} {_by(task, limit_of(task, self.now))}."
            options = self._late_ways_out(task, trial, result.late)
            if not self._choose(question, [*options, never]):
                return None
            accepted = accepted | {task.id}
        waiting = _waiting(self.original)
        self.state = trial
        outcome = self._outcome(subject)
        outcome.notes += _no_room(self.state, waiting | {subject})
        log.debug("planned %s: %s", outcome.task, self.state.blocks_of(subject))
        for move in outcome.moved:
            log.debug("moved %s from %s to %s", move.task.title, move.before, move.after)
        return outcome

    def _choose(self, question: str, options: list[Option]) -> bool:
        """Ask, and take on the chosen state. False means to change nothing."""
        labels = [option.label for option in options]
        log.debug("clash: %s Options: %s", question, labels)
        picked = self.asker.choose(question, labels)
        if picked is None or options[picked].state is None:
            return False
        self.state = options[picked].state
        return True

    def _late_ways_out(self, task: Task, trial: State, late: set[int]) -> list[Option]:
        """What the user could give up so that the rest fits. The first is suggested."""
        options = []
        rivals = [
            t
            for t in self.state.tasks.values()
            if in_pool(t) and t.priority < task.priority and limit_of(t, self.now)
        ]
        for rival in sorted(rivals, key=lambda t: (t.priority, -t.id)):
            state = _copy(self.state)
            self._park(state, rival.id)
            result = rebuild(_copy(state), self.now, self.settings, keep_until=self._soon())
            if task.id not in result.late and len(result.late) < len(late):
                options.append(Option(f"Leave {rival.title} unscheduled", state))
                break
        state = _copy(self.state)
        self._park(state, task.id)
        options.append(Option(f"Leave {task.title} unscheduled", state))
        if blocks := trial.blocks_of(task.id, "planned"):
            end = blocks[-1].end
            label = f"Finish {task.title} later, on {end:%a %-d %b at %-I:%M %p}"
            options.append(Option(label, _copy(self.state)))
        return options

    @staticmethod
    def _park(state: State, task_id: int) -> None:
        state.tasks[task_id].status = "parked"
        state.blocks = [b for b in state.blocks if b.task_id != task_id or b.state != "planned"]

    def _free_to_move(self, state: State, task_id: int) -> None:
        """Turn a fixed event into a pool task, near the time it had."""
        task = state.tasks[task_id]
        task.wanted, task.fixed_start = task.fixed_start, None
        task.pool_since = max(task.wanted.date(), self.now.date())
        if task.series_id:  # a repeat never leaves its day
            task.not_before = day_start(task.wanted.date())
            task.not_after = day_end(task.wanted.date())
        state.blocks = [b for b in state.blocks if b.task_id != task_id or b.state != "planned"]

    def _fixed_ways_out(self, new: Task, others: list[Task], names: str) -> list[Option]:
        """Fixed events never move, so one of them has to stop being fixed, or go."""
        options = []
        if new.series_id is None and not self.state.blocks_of(new.id):
            moved = _copy(self.state)
            self._free_to_move(moved, new.id)
            options.append(Option(f"Keep {names} fixed, make {new.title} pre-emptive", moved))
        started = any(b.start < self.now for t in others for b in self.state.blocks_of(t.id))
        if not started and all(t.series_id is None for t in others):
            moved = _copy(self.state)
            for other in others:
                self._free_to_move(moved, other.id)
            options.append(Option(f"Keep {new.title} fixed, make {names} pre-emptive", moved))
        dropped = _copy(self.state)
        for other in others:
            dropped.tasks[other.id].status = "skipped" if other.series_id else "cancelled"
            dropped.blocks = [
                b for b in dropped.blocks if b.task_id != other.id or b.state != "planned"
            ]
        verb = "Skip" if all(t.series_id for t in others) else "Cancel"
        options.append(Option(f"{verb} {names} that day", dropped))
        return options

    def _outcome(self, subject: int | None) -> Outcome:
        """Compare with the original calendar to report what else moved."""
        moved = moves_between(self.original, self.state, apart_from=subject)
        task = self.state.tasks.get(subject) if subject else None
        return Outcome(self.state, task, moved)


def _by(task: Task, limit: datetime | None) -> str:
    if limit is None:
        return "in the next four weeks"
    if limit == task.not_after:
        return f"on {task.not_before:%a %-d %b}"
    return f"before {limit:%a %-d %b %-I:%M %p}"


def moves_between(old: State, new: State, apart_from: int | None = None) -> list[Moved]:
    """Tasks in both calendars whose upcoming blocks differ."""
    moved = []
    for task_id, task in new.tasks.items():
        if task_id == apart_from or task_id not in old.tasks:
            continue
        before, after = (s.blocks_of(task_id, "planned") for s in (old, new))
        if before != after:
            moved.append(Moved(task, copy.deepcopy(before), copy.deepcopy(after)))
    return moved


def _can_change(task: Task) -> bool:
    return task.status in ("active", "waiting", "parked")


def upcoming(state: State, now: datetime) -> list[Task]:
    """Tasks that can still be changed, soonest first."""

    def when(task: Task) -> datetime:
        blocks = state.blocks_of(task.id, "planned")
        if blocks:
            return blocks[0].start
        return task.fixed_start or task.deadline or day_start(task.occurrence or date.max)

    return sorted((t for t in state.tasks.values() if _can_change(t)), key=when)


def recent(state: State, now: datetime) -> list[Task]:
    """Tasks that started in the last week, latest first: the ones that may have been missed."""
    since = now - timedelta(days=7)
    latest: dict[int, datetime] = {}
    for block in state.blocks:
        if since <= block.start < now and block.state != "missed" and not block.interrupted:
            latest[block.task_id] = max(block.start, latest.get(block.task_id, since))
    usable = [
        i
        for i in latest
        if state.tasks[i].status in ("active", "waiting", "done", "parked")
        and state.tasks[i].kind != "break"
    ]
    return [state.tasks[i] for i in sorted(usable, key=latest.get, reverse=True)]
