"""What the user can do to the calendar: add, change, cancel, report, and keep it current."""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Protocol

from .config import Settings
from .model import Block, Series, State, Task, day_end, day_start
from .scheduler import FixedConflict, NoRoom, Option, Plan, limit_of

log = logging.getLogger(__name__)

REPEAT_AHEAD = 28  # days of repeating tasks kept on the calendar
MISSES_BEFORE_ASKING = 3


class Problem(Exception):
    """Something the user needs to hear. Nothing was changed."""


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
    days: list[int] | None = None  # for a whole series
    until: date | None = None

    def is_empty(self) -> bool:
        return all(value is None for value in vars(self).values())


@dataclass
class Moved:
    task: Task
    before: list[Block]
    after: list[Block]


@dataclass
class Outcome:
    state: State
    task: Task | None = None
    moved: list[Moved] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def refresh(state: State, now: datetime, settings: Settings) -> list[str]:
    """Bring the calendar up to date: past blocks count as done, and repeats are filled in."""
    for block in state.blocks:
        if block.state == "planned" and block.end <= now:
            block.state, block.credit = "done", block.minutes
    for task in state.tasks.values():
        if task.status != "active":
            continue
        if task.kind == "reminder":
            if task.fixed_start <= now:
                task.status = "done"
        elif state.remaining(task) <= 0:
            task.status = "done"
    last = now.date() + timedelta(days=REPEAT_AHEAD)
    return _fill_repeats(state, now.date(), last, now, settings)


def with_later_repeats(
    state: State, first: date, last: date, now: datetime, settings: Settings
) -> State:
    """The calendar with repeats filled in on these days too, for looking beyond REPEAT_AHEAD.

    It is a copy to show, not to save: repeats that far off are planned when they get closer.
    """
    first = max(first, now.date() + timedelta(days=REPEAT_AHEAD + 1))
    if last < first:
        return state
    state = _copy(state)
    _fill_repeats(state, first, last, now, settings)
    return state


def _fill_repeats(
    state: State, first: date, last: date, now: datetime, settings: Settings
) -> list[str]:
    known = {(t.series_id, t.occurrence) for t in state.tasks.values() if t.series_id}
    added = []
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

    notes = []
    added.sort(key=lambda t: (t.fixed_start is None, t.occurrence, t.id))
    for task in added:
        if task.kind == "reminder":
            continue
        plan = Plan(_copy(state), now, settings)
        try:
            plan.place(task.id)
        except FixedConflict as clash:
            state.tasks[task.id].status = "skipped"
            notes.append(
                f"Skipped {task.title} on {task.occurrence:%a %d %b}:"
                f" {clash.others[0].title} is already then."
            )
        except NoRoom as clash:
            # A repeat never pushes another task out for good, so it gives way itself.
            state.tasks[task.id].status = "parked"
            notes.append(
                f"No room for {task.title} on {task.occurrence:%a %d %b}"
                + ("." if clash.task.id == task.id else f" without losing {clash.task.title}.")
            )
        else:
            state.tasks, state.blocks = plan.state.tasks, plan.state.blocks
    return notes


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
        series_id=series.id,
        occurrence=day,
    )
    if series.start:
        task.fixed_start = datetime.combine(day, series.start)
        return task if task.fixed_start >= now else None
    task.not_before = datetime.combine(day, series.after or time())
    task.not_after = datetime.combine(day, series.before) if series.before else day_end(day)
    if min(task.not_after, settings.end_of_hours(day)) <= now + timedelta(minutes=task.duration):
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
        self.settings = settings
        self.asker = asker

    # Adding

    def add(self, task: Task, urgent: bool = False) -> Outcome | None:
        """Place a new task. None means the user chose not to add it."""
        if task.fixed_start and task.fixed_start < self.now:
            raise Problem(f"{task.fixed_start:%a %d %b %-I:%M %p} has already passed.")
        task.id = self.state.next_task_id()
        self.state.tasks[task.id] = task
        return self._settle([task.id], task.id, urgent)

    def add_series(self, series: Series) -> Outcome | None:
        series.id = self.state.next_series_id()
        self.state.series[series.id] = series
        notes = refresh(self.state, self.now, self.settings)
        new = [t for t in self.state.tasks.values() if t.series_id == series.id]
        if not new:
            raise Problem("That repeat has no days left to happen on.")
        placed = [t for t in new if t.status == "active"]
        if not placed:
            raise Problem(" ".join(notes[:3]))
        if notes:
            for note in notes[:5]:
                self._say(note)
            if len(notes) > 5:
                self._say(f"...and {len(notes) - 5} more like that.")
            question = f"{series.title} doesn't fit on {len(notes)} of the next {len(new)} days."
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
        if change.title:
            task.title = change.title
        for name in ("priority", "demand", "splittable"):
            value = getattr(change, name)
            if value is not None:
                setattr(task, name, value)
                task.guesses = [g for g in task.guesses if g != name]
        if change.duration:
            task.duration = change.duration
        if change.extra:
            task.duration += change.extra
        if change.deadline:
            task.deadline, task.late_ok = change.deadline, False

        if task.kind == "reminder":
            self._move_reminder(task, change)
            return self._outcome(task_id)

        retimed = any((change.day, change.start, change.after, change.before))
        if retimed:
            self._retime(task, change)
        reshaped = change.duration or change.deadline or change.splittable is not None
        plan = Plan(self.state, self.now, self.settings)
        lengthened = False
        if change.extra and not (retimed or reshaped or task.fixed_start):
            lengthened = plan.lengthen(task, change.extra)
            if not lengthened and not task.splittable:
                if any(b.start < self.now for b in self.state.blocks_of(task_id, "planned")):
                    raise Problem(
                        f"{task.title} can't run longer without passing its deadline,"
                        " your available hours or something fixed."
                    )
                plan.clear(task_id)
        if retimed or reshaped or (change.extra and task.fixed_start):
            if task.fixed_start:
                self._drop_planned(task_id)
            else:
                plan.clear(task_id)
        if retimed or reshaped or change.extra:
            task.status = "active"
            if not task.fixed_start and self.state.remaining(task) <= 0:
                return self.done(task_id)
        return self._settle([task_id, *plan.queue], task_id)

    def _move_reminder(self, task: Task, change: Change) -> None:
        moment = datetime.combine(
            change.day or task.fixed_start.date(), change.start or task.fixed_start.time()
        )
        if moment != task.fixed_start:
            if moment < self.now:
                raise Problem(f"{moment:%a %d %b %-I:%M %p} has already passed.")
            task.fixed_start, task.status = moment, "active"

    def _retime(self, task: Task, change: Change) -> None:
        planned = self.state.blocks_of(task.id, "planned")
        current = task.fixed_start or (planned[0].start if planned else task.not_before)
        day = change.day or (current.date() if current else self.now.date())
        if change.start or (task.fixed_start and not (change.after or change.before)):
            moment = datetime.combine(day, change.start or task.fixed_start.time())
            if moment < self.now:
                raise Problem(f"{moment:%a %d %b %-I:%M %p} has already passed.")
            task.fixed_start, task.not_before, task.not_after = moment, None, None
        else:
            task.fixed_start = None
            task.not_before = datetime.combine(day, change.after or time())
            task.not_after = datetime.combine(day, change.before) if change.before else day_end(day)
            if task.not_after <= self.now:
                raise Problem(f"{day:%a %d %b} has already passed.")
            if change.day and task.deadline and task.not_before >= task.deadline:
                task.deadline = None  # they moved it past the old deadline on purpose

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
        if change.extra:
            series.duration += change.extra
        if change.after or change.before:
            series.start = None
        elif change.start:
            series.after = series.before = None
        if change.day and not change.days:
            series.days = [change.day.weekday()]
        self._remove_upcoming(series_id)
        notes = refresh(self.state, self.now, self.settings)
        upcoming = [
            t
            for t in self.state.tasks.values()
            if t.series_id == series_id and t.status in ("active", "parked")
        ]
        if not upcoming:
            raise Problem("That would leave no upcoming days.")
        first = min(upcoming, key=lambda t: (t.status != "active", t.occurrence))
        outcome = self._outcome(first.id)
        outcome.notes += notes
        return outcome

    def _remove_upcoming(self, series_id: int) -> None:
        """Forget occurrences that haven't started. Skipped and finished ones stay on record."""
        gone = set()
        for task in self.state.tasks.values():
            if task.series_id != series_id or task.status not in ("active", "parked"):
                continue
            blocks = self.state.blocks_of(task.id)
            if not any(b.start < self.now for b in blocks):
                gone.add(task.id)
        self.state.tasks = {i: t for i, t in self.state.tasks.items() if i not in gone}
        self.state.blocks = [b for b in self.state.blocks if b.task_id not in gone]

    def cancel(self, task_id: int) -> Outcome:
        self.state.tasks[task_id].status = "cancelled"
        Plan(self.state, self.now, self.settings).erase(task_id)
        return self._outcome(task_id)

    def cancel_series(self, series_id: int) -> Outcome:
        self.state.series[series_id].active = False
        self._remove_upcoming(series_id)
        return self._outcome(None)

    # Reporting

    def done(self, task_id: int) -> Outcome:
        self.state.tasks[task_id].status = "done"
        Plan(self.state, self.now, self.settings).clear(task_id)
        return self._outcome(task_id)

    def missed(
        self, task_id: int, fraction: float = 0, remaining: int | None = None
    ) -> Outcome | None:
        """The user didn't do it, or did only part. What's left moves to the next good slot."""
        task = self.state.tasks[task_id]
        started = [
            b for b in self.state.blocks_of(task_id) if b.start < self.now and b.state != "missed"
        ]
        if not started:
            raise Problem(f"{task.title} hasn't started yet.")
        last = started[-1]
        last.end = min(last.end, self.now)
        last.state, last.credit = "missed", 0

        if task.series_id:
            task.status = "skipped"
            Plan(self.state, self.now, self.settings).clear(task_id)
            return self._outcome(task_id)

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

        task.status = "active"
        task.fixed_start = task.not_before = task.not_after = None
        if self.state.unplanned(task) < 0:
            self._drop_planned(task_id)
        if task.misses >= MISSES_BEFORE_ASKING and not self._rethink(task):
            return self.cancel(task_id)
        outcome = self._settle([task_id], task_id)
        if outcome and task.deadline and task.deadline <= self.now:
            outcome.notes.append("Its deadline has passed, so I gave it the next good slot.")
        return outcome

    def _rethink(self, task: Task) -> bool:
        """After several misses, ask what would help. False means drop the task."""
        left = self.state.remaining(task)
        half = max(self.settings.min_chunk_minutes, left // 2)
        options = {}
        if left >= 2 * self.settings.min_chunk_minutes:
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
            self._drop_planned(task.id)
        elif choice == "split":
            task.splittable, task.max_chunk = True, self.settings.min_chunk_minutes
            self._drop_planned(task.id)
        return choice != "drop"

    def _drop_planned(self, task_id: int) -> None:
        self.state.blocks = [
            b for b in self.state.blocks if b.task_id != task_id or b.state != "planned"
        ]

    # Finishing up

    def _settle(self, place: list[int], subject: int, urgent: bool = False) -> Outcome | None:
        """Place tasks, putting each clash to the user until none are left."""
        plan = Plan(self.state, self.now, self.settings)
        before = plan.back_to_back()
        waiting = place
        while True:
            try:
                plan.place(*waiting, urgent=urgent)
                break
            except NoRoom as clash:
                options = plan.ways_out(clash.task)
                limit = limit_of(clash.task, self.now)
                by = f" before {limit:%a %d %b %-I:%M %p}" if limit else ""
                question = f"There isn't room for {clash.task.title}{by}."
            except FixedConflict as clash:
                options = self._fixed_ways_out(plan, clash)
                names = " and ".join(sorted({t.title for t in clash.others}))
                question = f"{clash.task.title} overlaps {names}."
            waiting, urgent = [], False
            is_new = subject not in self.original.tasks
            options.append(Option("Don't add it" if is_new else "Leave things as they were", None))
            log.debug("clash: %s Options: %s", question, [o.label for o in options])
            picked = self.asker.choose(question, [o.label for o in options])
            if picked is None or options[picked].plan is None:
                return None
            plan = options[picked].plan
        self.state = plan.state
        outcome = self._outcome(subject)
        log.debug("planned %s: %s", outcome.task, self.state.blocks_of(subject))
        for move in outcome.moved:
            log.debug("moved %s from %s to %s", move.task.title, move.before, move.after)
        for first, second in sorted(plan.back_to_back() - before):
            names = self.state.tasks[first].title, self.state.tasks[second].title
            outcome.notes.append(
                f"{names[0]} and {names[1]} are both demanding and back to back,"
                " because nothing else fits."
            )
        return outcome

    def _fixed_ways_out(self, plan: Plan, clash: FixedConflict) -> list[Option]:
        names = " and ".join(sorted({t.title for t in clash.others}))
        options = []
        under_way = any(
            b.start < self.now for t in clash.others for b in plan.state.blocks_of(t.id, "planned")
        )
        if not under_way and all(t.series_id is None for t in clash.others):
            moved = plan._branch()
            for other in clash.others:
                moved.clear(other.id)
                moved.state.tasks[other.id].fixed_start = None
                moved.queue.append(other.id)
            options.append(Option(f"Move {names} to another time", moved))
        dropped = plan._branch()
        for other in clash.others:
            status = "skipped" if other.series_id else "cancelled"
            dropped.state.tasks[other.id].status = status
            dropped.erase(other.id)
        verb = "Skip" if all(t.series_id for t in clash.others) else "Cancel"
        options.append(Option(f"{verb} {names} that day", dropped))
        return options

    def _outcome(self, subject: int | None) -> Outcome:
        """Compare with the original calendar to report what else moved."""
        moved = moves_between(self.original, self.state, apart_from=subject)
        task = self.state.tasks.get(subject) if subject else None
        return Outcome(self.state, task, moved)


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


def upcoming(state: State, now: datetime) -> list[Task]:
    """Tasks that can still be changed, soonest first."""

    def when(task: Task) -> datetime:
        blocks = state.blocks_of(task.id, "planned")
        if blocks:
            return blocks[0].start
        return task.fixed_start or task.deadline or day_start(task.occurrence or date.max)

    return sorted((t for t in state.tasks.values() if t.status in ("active", "parked")), key=when)


def recent(state: State, now: datetime) -> list[Task]:
    """Tasks that started in the last week, latest first: the ones that may have been missed."""
    since = now - timedelta(days=7)
    latest: dict[int, datetime] = {}
    for block in state.blocks:
        if since <= block.start < now and block.state != "missed" and not block.interrupted:
            latest[block.task_id] = max(block.start, latest.get(block.task_id, since))
    usable = [i for i in latest if state.tasks[i].status in ("active", "done", "parked")]
    return [state.tasks[i] for i in sorted(usable, key=latest.get, reverse=True)]
