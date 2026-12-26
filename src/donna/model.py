"""The calendar's data: tasks, repeating series, and the blocks of time they occupy.

All times are naive local datetimes, following the PC's clock.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

LOW, MEDIUM, HIGH = 1, 2, 3
LEVELS = {LOW: "low", MEDIUM: "medium", HIGH: "high"}


@dataclass
class Task:
    id: int
    title: str
    kind: str = "task"  # task | reminder | break
    duration: int = 0  # minutes of work; 0 only for reminders
    priority: int = MEDIUM
    demand: int = MEDIUM
    splittable: bool = True  # False means it is done in one go, without breaks
    fixed_start: datetime | None = None
    deadline: datetime | None = None
    not_before: datetime | None = None  # the day the user asked for
    not_after: datetime | None = None
    after: time | None = None  # the part of any day it may use, e.g. "only after 1 pm"
    before: time | None = None
    max_chunk: int | None = None  # longest part, in minutes of work
    # active | done | cancelled | skipped
    # waiting: there was no room, so it gets a slot as soon as there is
    # parked: the user chose to leave it out
    status: str = "active"
    misses: int = 0
    pool_since: date | None = None  # the first day it could have been done
    urgent: bool = False
    resume: bool = False  # it was interrupted, so it goes on next
    wanted: datetime | None = None  # the time it had before something else took it
    confirmed: bool = False  # the user said it was done, so it is never taken back
    open: bool = False  # a break that lasts until the user is back
    guesses: list[str] = field(default_factory=list)
    series_id: int | None = None
    occurrence: date | None = None


@dataclass
class Series:
    id: int
    title: str
    days: list[int]  # Monday is 0
    start_date: date
    kind: str = "task"
    start: time | None = None
    after: time | None = None
    before: time | None = None
    max_chunk: int | None = None
    duration: int = 0
    priority: int = MEDIUM
    demand: int = MEDIUM
    splittable: bool = True
    until: date | None = None
    active: bool = True
    guesses: list[str] = field(default_factory=list)


@dataclass
class Block:
    task_id: int
    start: datetime
    end: datetime
    state: str = "planned"  # planned | done | missed
    credit: int = 0  # minutes of the task this block got done, once it is over
    work: int | None = None  # minutes of work, if short breaks make the block longer than that
    interrupted: bool = False  # only in calendars from earlier versions

    @property
    def minutes(self) -> int:
        return minutes_between(self.start, self.end)

    @property
    def effort(self) -> int:
        return self.minutes if self.work is None else self.work


@dataclass
class DayEnd:
    """How late the user can work on one particular day."""

    day: date
    end: datetime


@dataclass
class State:
    tasks: dict[int, Task] = field(default_factory=dict)
    series: dict[int, Series] = field(default_factory=dict)
    blocks: list[Block] = field(default_factory=list)
    ends: dict[date, DayEnd] = field(default_factory=dict)

    def next_task_id(self) -> int:
        return max(self.tasks, default=0) + 1

    def next_series_id(self) -> int:
        return max(self.series, default=0) + 1

    def blocks_of(self, task_id: int, state: str | None = None) -> list[Block]:
        found = [b for b in self.blocks if b.task_id == task_id and state in (None, b.state)]
        return sorted(found, key=lambda b: b.start)

    def remaining(self, task: Task) -> int:
        return task.duration - sum(b.credit for b in self.blocks if b.task_id == task.id)

    def unplanned(self, task: Task) -> int:
        """Minutes of the task that have no block yet."""
        planned = sum(b.effort for b in self.blocks_of(task.id, "planned"))
        return self.remaining(task) - planned


def minutes_between(start: datetime, end: datetime) -> int:
    return int((end - start).total_seconds() // 60)


def day_start(day: date) -> datetime:
    return datetime.combine(day, time())


def day_end(day: date) -> datetime:
    return day_start(day + timedelta(days=1))
