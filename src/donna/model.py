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
    kind: str = "task"  # task | reminder
    duration: int = 0  # minutes; 0 only for reminders
    priority: int = MEDIUM
    demand: int = MEDIUM
    splittable: bool = True  # False means it is never split or interrupted
    fixed_start: datetime | None = None
    deadline: datetime | None = None
    not_before: datetime | None = None  # where the user asked for it, e.g. "tomorrow morning"
    not_after: datetime | None = None
    max_chunk: int | None = None
    status: str = "active"  # active | done | cancelled | skipped | parked
    misses: int = 0
    use_slack: bool = False  # the user gave up protected free time for this task
    late_ok: bool = False  # the user accepted finishing after the deadline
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
    interrupted: bool = False

    @property
    def minutes(self) -> int:
        return minutes_between(self.start, self.end)


@dataclass
class State:
    tasks: dict[int, Task] = field(default_factory=dict)
    series: dict[int, Series] = field(default_factory=dict)
    blocks: list[Block] = field(default_factory=list)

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
        planned = sum(b.minutes for b in self.blocks_of(task.id, "planned"))
        return self.remaining(task) - planned


def minutes_between(start: datetime, end: datetime) -> int:
    return int((end - start).total_seconds() // 60)


def day_start(day: date) -> datetime:
    return datetime.combine(day, time())


def day_end(day: date) -> datetime:
    return day_start(day + timedelta(days=1))
