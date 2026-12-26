"""Decides when tasks happen. Plain code with no AI, so the rules hold every time.

Never broken: fixed tasks stay put, nothing overlaps, flexible tasks stay inside the available
hours and the protected slack, and unsplittable tasks are never split or interrupted.

Then, in order: meet deadlines, respect priority, keep demanding tasks apart, move little.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from itertools import combinations

from .config import Settings
from .model import HIGH, Block, State, Task, day_start, minutes_between

GRID = 5  # minutes; flexible tasks start on multiples of this
SOON = timedelta(days=7)  # tasks without a deadline get a slot this soon if they can
HORIZON = timedelta(days=28)
MAX_PAIR_CANDIDATES = 12


class NoRoom(Exception):
    """A task can't fit before its limit without the user giving something up."""

    def __init__(self, task: Task):
        super().__init__(task.title)
        self.task = task


class FixedConflict(Exception):
    """A fixed task overlaps something that may not move."""

    def __init__(self, task: Task, others: list[Task]):
        super().__init__(task.title)
        self.task = task
        self.others = others


@dataclass
class Option:
    """One way out of a clash, already worked out."""

    label: str
    plan: Plan | None  # None leaves the calendar as it was


def round_up(moment: datetime) -> datetime:
    floor = moment.replace(minute=moment.minute - moment.minute % GRID, second=0, microsecond=0)
    return floor if floor == moment else floor + timedelta(minutes=GRID)


def limit_of(task: Task, now: datetime) -> datetime | None:
    """The moment the task must be finished by. A limit already missed no longer counts."""
    if task.late_ok:
        return None
    limits = [t for t in (task.deadline, task.not_after) if t and t > now]
    return min(limits, default=None)


class Plan:
    def __init__(self, state: State, now: datetime, settings: Settings):
        self.state = state
        self.now = now
        self.settings = settings
        self.queue: list[int] = []
        self.urgent: set[int] = set()

    # Copies

    def _trial(self) -> Plan:
        """A copy for trying moves. Shares tasks, which a trial never changes."""
        blocks = [copy.copy(b) for b in self.state.blocks]
        plan = Plan(State(self.state.tasks, self.state.series, blocks), self.now, self.settings)
        plan.queue, plan.urgent = list(self.queue), set(self.urgent)
        return plan

    def _branch(self) -> Plan:
        """A copy whose tasks can change too."""
        plan = self._trial()
        plan.state.tasks = {i: copy.copy(t) for i, t in self.state.tasks.items()}
        return plan

    def _adopt(self, other: Plan) -> None:
        self.state.blocks = other.state.blocks
        self.queue = other.queue

    # Reading the plan

    def _task(self, block: Block) -> Task:
        return self.state.tasks[block.task_id]

    def _is_hard(self, block: Block) -> bool:
        """Blocks that never move: fixed ones, finished ones, and an unbreakable one under way."""
        task = self._task(block)
        under_way = block.start < self.now
        return (
            block.state != "planned"
            or block.interrupted
            or task.fixed_start is not None
            or (under_way and not task.splittable)
        )

    def _movable(self, *, frozen_too: bool, apart_from: Task) -> list[Block]:
        thaw = self.now + timedelta(minutes=self.settings.freeze_minutes)
        blocks = [
            b
            for b in self.state.blocks
            if b.end > self.now
            and b.task_id != apart_from.id
            and not self._is_hard(b)
            and (frozen_too or b.start >= thaw)
        ]
        return sorted(blocks, key=self._weakness)

    def _weakness(self, block: Block):
        task = self._task(block)
        return limit_of(task, self.now) is not None, task.priority, block.minutes, block.start

    def _free(self, task: Task, upper: datetime, apart: bool) -> Iterator[tuple]:
        """Free stretches the task could use, earliest first."""
        lower = round_up(max(self.now, task.not_before or self.now))
        busy = []
        for block in self.state.blocks:
            if block.state == "missed":
                continue
            gap = 0 if block.interrupted else self.settings.gap_minutes
            if apart and task.demand == HIGH and self._task(block).demand == HIGH:
                gap = max(gap, self.settings.recovery_minutes)
            pad = timedelta(minutes=gap)
            if block.end + pad > lower and block.start - pad < upper:
                busy.append((block.start - pad, block.end + pad))
        busy.sort()

        day = lower.date()
        while day_start(day) < upper:
            for start, end in self.settings.windows(day):
                cursor, end = round_up(max(start, lower)), min(end, upper)
                for busy_start, busy_end in busy:
                    if busy_end <= cursor:
                        continue
                    if busy_start >= end:
                        break
                    if busy_start > cursor:
                        yield cursor, busy_start
                    cursor = round_up(busy_end)
                if cursor < end:
                    yield cursor, end
            day += timedelta(days=1)

    def budget(self, day) -> int:
        """Minutes Donna may still plan on this day while keeping the slack free."""
        free = used = 0
        for start, end in self.settings.windows(day):
            start = max(start, self.now)
            if start >= end:
                continue
            free += minutes_between(start, end)
            for block in self.state.blocks:
                if block.state == "missed":
                    continue
                overlap = minutes_between(max(start, block.start), min(end, block.end))
                if overlap <= 0:
                    continue
                if self._task(block).fixed_start:
                    free -= overlap
                else:
                    used += overlap
        return free * (100 - self.settings.slack_percent) // 100 - used

    # Placing without moving anything

    def _fit(self, task: Task, need: int, upper: datetime, apart: bool, soonest=False) -> bool:
        """Put `need` minutes of the task into free time, whole if possible."""
        attempts = [self._fit_whole, self._fit_split]
        if soonest:
            attempts.reverse()
        return any(attempt(task, need, upper, apart) for attempt in attempts)

    def _room(self, task: Task, start: datetime, end: datetime, budgets: dict) -> int:
        room = minutes_between(start, end)
        if task.use_slack or task.id in self.urgent:
            return room
        day = start.date()
        if day not in budgets:
            budgets[day] = self.budget(day)
        return min(room, budgets[day])

    def _fit_whole(self, task, need, upper, apart) -> bool:
        if need > self._largest_piece(task, need):
            return False
        budgets: dict = {}
        for start, end in self._free(task, upper, apart):
            if self._room(task, start, end, budgets) >= need:
                self._add(task, start, need)
                return True
        return False

    def _fit_split(self, task, need, upper, apart) -> bool:
        smallest = self.settings.min_chunk_minutes
        if not task.splittable or need < 2 * smallest:
            return False
        before = list(self.state.blocks)
        while need:
            budgets: dict = {}
            for start, end in self._free(task, upper, apart):
                piece = min(self._room(task, start, end, budgets), need)
                piece = min(piece, self._largest_piece(task, need))
                if piece < need:
                    piece -= piece % GRID
                    if need - piece < smallest:
                        piece = need - smallest  # don't leave a scrap for later
                if piece >= smallest:
                    self._add(task, start, piece)
                    need -= piece
                    break
            else:
                self.state.blocks = before
                return False
        return True

    def _largest_piece(self, task: Task, need: int) -> int:
        if task.max_chunk and need >= 2 * self.settings.min_chunk_minutes:
            return task.max_chunk
        return need

    def _add(self, task: Task, start: datetime, minutes: int) -> None:
        self.state.blocks.append(Block(task.id, start, start + timedelta(minutes=minutes)))

    # Moving things

    def _lift(self, block: Block, cut_at: datetime | None = None) -> tuple[int, int]:
        """Take a block off the plan, keeping the part already done. Returns (task, minutes)."""
        self.state.blocks.remove(block)
        minutes = block.minutes
        cut = max(cut_at or self.now, block.start)
        if block.start < self.now or cut_at:
            cut = min(round_up(cut), block.end)
            if cut > block.start:
                self.state.blocks.append(replace(block, end=cut, interrupted=True))
            minutes = minutes_between(cut, block.end)
        return block.task_id, minutes

    def _upper(self, task: Task) -> datetime:
        start = max(self.now, task.not_before or self.now)
        return limit_of(task, self.now) or start + HORIZON

    def _swap(self, task: Task, need: int, blocks, apart: bool, rebuild=False) -> Plan | None:
        """Lift these blocks, place the task, then find the lifted ones new slots."""
        trial = self._trial()
        needs: dict[int, int] = {}
        for block in blocks:
            task_id, minutes = trial._lift(block)
            needs[task_id] = needs.get(task_id, 0) + minutes
        lifted = [(self.state.tasks[i], minutes) for i, minutes in needs.items() if minutes]
        lifted.sort(key=lambda item: self._rank(item[0]))
        order = [(task, need), *lifted]
        if rebuild:
            order.sort(key=lambda item: self._rank(item[0]))
        for item, minutes in order:
            if not trial._fit(item, minutes, trial._upper(item), apart):
                return None
        return trial

    def _rank(self, task: Task):
        return limit_of(task, self.now) or datetime.max, -task.priority, task.id

    def _make_room(self, task: Task, need: int, upper: datetime) -> Plan | None:
        """Fit a task with a limit by moving as little as possible."""
        for frozen_too, apart in ((False, True), (True, True), (True, False)):
            if not apart:
                trial = self._trial()
                if trial._fit(task, need, upper, apart):
                    return trial
            movable = [
                b for b in self._movable(frozen_too=frozen_too, apart_from=task) if b.start < upper
            ]
            for block in movable:
                if trial := self._swap(task, need, [block], apart):
                    return trial
            for pair in combinations(movable[:MAX_PAIR_CANDIDATES], 2):
                if trial := self._swap(task, need, pair, apart):
                    return trial
            if len(movable) > 2 and (trial := self._swap(task, need, movable, apart, rebuild=True)):
                return trial
        return None

    def _outrank(self, task: Task, need: int, direct: Plan) -> Plan:
        """Use a less important task's slot if that finishes this one on an earlier day."""

        def finish(plan: Plan):
            return max(b.end for b in plan.state.blocks_of(task.id, "planned")).date()

        best = direct
        for block in self._movable(frozen_too=False, apart_from=task):
            if self._task(block).priority < task.priority and block.start.date() < finish(best):
                trial = self._swap(task, need, [block], apart=True)
                if trial and finish(trial) < finish(best):
                    best = trial
        return best

    def _place(self, task: Task) -> None:
        need = self.state.unplanned(task)
        if task.kind == "reminder" or task.status != "active" or need <= 0:
            return
        if task.fixed_start:
            self._place_fixed(task, need)
            return
        if task.id in self.urgent:
            self._place_urgent(task, need)
            return

        limit = limit_of(task, self.now)
        start = max(self.now, task.not_before or self.now)
        direct = self._trial()
        if direct._fit(task, need, limit or start + SOON, apart=True):
            self._adopt(self._outrank(task, need, direct))
        elif limit:
            found = self._make_room(task, need, limit)
            if not found:
                raise NoRoom(task)
            self._adopt(found)
        elif not any(self._fit(task, need, start + HORIZON, apart) for apart in (True, False)):
            raise NoRoom(task)

    def _place_fixed(self, task: Task, need: int) -> None:
        block = Block(task.id, task.fixed_start, task.fixed_start + timedelta(minutes=need))
        overlapping = [
            b
            for b in self.state.blocks
            if b.state == "planned" and b.start < block.end and block.start < b.end
        ]
        blockers = [b for b in overlapping if self._is_hard(b) and not b.interrupted]
        if blockers:
            raise FixedConflict(task, [self._task(b) for b in blockers])
        self._displace([block], overlapping, too_close=self._too_close(task, [block]))

    def _place_urgent(self, task: Task, need: int) -> None:
        """Start as soon as anything unmovable allows, and send the rest elsewhere."""
        cleared = self._trial()
        for block in cleared._movable(frozen_too=True, apart_from=task):
            cleared._lift(block)
        existing = len(cleared.state.blocks)
        if not cleared._fit(task, need, self._upper(task), apart=False, soonest=True):
            raise NoRoom(task)
        added = cleared.state.blocks[existing:]
        gap = timedelta(minutes=self.settings.gap_minutes)
        in_the_way = [
            b
            for b in self._movable(frozen_too=True, apart_from=task)
            if any(b.start < new.end + gap and new.start < b.end + gap for new in added)
        ]
        self._displace(added, in_the_way, too_close=self._too_close(task, added))

    def _too_close(self, task: Task, added: list[Block]) -> list[Block]:
        """Demanding blocks, not yet started, that the new ones leave without a break."""
        if task.demand != HIGH:
            return []
        rest = timedelta(minutes=self.settings.recovery_minutes)
        return [
            b
            for b in self._movable(frozen_too=True, apart_from=task)
            if b.start >= self.now
            and self._task(b).demand == HIGH
            and any(b.start < new.end + rest and new.start < b.end + rest for new in added)
        ]

    def _displace(self, added: list[Block], in_the_way: list[Block], too_close: list[Block]):
        first = min(b.start for b in added)
        moved = []
        for block in in_the_way:
            if not self._is_hard(block):
                cut = max(first, self.now) if block.start < self.now else None
                moved.append(self._lift(block, cut)[0])
        for block in too_close:
            if block not in in_the_way:
                moved.append(self._lift(block)[0])
        self.state.blocks += added
        self.queue += sorted(set(moved), key=lambda i: self._rank(self.state.tasks[i]))

    def lengthen(self, task: Task, minutes: int) -> bool:
        """Keep going with a task that is under way. False if that would break a rule."""
        current = next(
            (
                b
                for b in self.state.blocks_of(task.id, "planned")
                if b.start < self.now and not b.interrupted
            ),
            None,
        )
        if current is None:
            return False
        end = current.end + timedelta(minutes=minutes)
        limit = limit_of(task, self.now)
        if limit and end > limit:
            return False
        windows = self.settings.windows(current.start.date())
        in_the_way = [
            b
            for b in self.state.blocks
            if b.state == "planned" and b.start < end and b.end > current.end
        ]
        if any(self._is_hard(b) or b.task_id == task.id for b in in_the_way) or not any(
            current.end <= closes and end <= closes for _, closes in windows
        ):
            return False
        self.state.blocks.remove(current)
        longer = replace(current, end=end)
        self._displace([longer], in_the_way, too_close=self._too_close(task, [longer]))
        return True

    # The way in

    def place(self, *task_ids: int, urgent: bool = False) -> None:
        """Give tasks their time. On a clash, raises with the plan ready for `ways_out`."""
        self.queue += task_ids
        if urgent:
            self.urgent.update(task_ids)
        while self.queue:
            self._place(self.state.tasks[self.queue[0]])
            self.queue.pop(0)

    def ways_out(self, task: Task) -> list[Option]:
        """What the user could give up so that everything else fits. The first is suggested."""
        options = []

        def offer(label: str, plan: Plan) -> bool:
            try:
                plan._place(plan.state.tasks[task.id])
            except (NoRoom, FixedConflict):
                return False
            options.append(Option(label, plan))
            return True

        limit = limit_of(task, self.now)
        rivals = {
            b.task_id: self._task(b)
            for b in self._movable(frozen_too=True, apart_from=task)
            if not limit or b.start < limit
        }
        by_importance = sorted(
            (t for t in rivals.values() if t.priority < task.priority),
            key=lambda t: (t.priority, limit_of(t, self.now) is not None),
        )
        for rival in by_importance:
            plan = self._branch()
            plan.park(rival.id)
            if offer(f"Leave {rival.title} unscheduled", plan):
                break

        plan = self._branch()
        plan.park(task.id)
        options.append(Option(f"Leave {task.title} unscheduled", plan))

        plan = self._branch()
        plan.state.tasks[task.id].use_slack = True
        offer("Use some of your protected free time", plan)

        if limit:
            plan = self._branch()
            late = plan.state.tasks[task.id]
            late.late_ok, late.not_before, late.not_after = True, None, None
            if offer("", plan):
                end = max(b.end for b in plan.state.blocks_of(task.id, "planned"))
                options[-1].label = f"Finish {task.title} later, on {end:%a %d %b at %-I:%M %p}"

        return options

    def park(self, task_id: int) -> None:
        self.state.tasks[task_id].status = "parked"
        self.clear(task_id)

    def clear(self, task_id: int) -> None:
        """Drop the task's future blocks, keeping the part of one under way that is done."""
        for block in self.state.blocks_of(task_id, "planned"):
            if not block.interrupted:
                self._lift(block)

    def erase(self, task_id: int) -> None:
        """Drop the task's blocks that aren't over, including all of one under way."""
        self.state.blocks = [
            b for b in self.state.blocks if b.task_id != task_id or b.state != "planned"
        ]

    def back_to_back(self) -> set[tuple[int, int]]:
        """Pairs of upcoming demanding blocks without a break between them."""
        rest = timedelta(minutes=self.settings.recovery_minutes)
        blocks = sorted(
            (b for b in self.state.blocks if b.state == "planned" and self._task(b).demand == HIGH),
            key=lambda b: b.start,
        )
        return {
            (a.task_id, b.task_id)
            for a, b in zip(blocks, blocks[1:], strict=False)
            if b.start - a.end < rest
        }
