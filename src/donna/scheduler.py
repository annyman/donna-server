"""Decides when tasks happen. Plain code with no AI, so the rules hold every time.

It works like a CPU scheduler. Fixed events are reserved time, and everything else waits in a
pool. After each change the pool is laid out again from nothing, so changes can't pile up into a
tangle, and every unfinished minute ends up either on the calendar or in `waiting`.

Never broken: fixed events stay put, nothing overlaps, pool tasks stay inside the available hours,
and unsplittable tasks are done in one go.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta

from .config import Settings
from .model import HIGH, Block, State, Task, day_end, day_start, minutes_between

GRID = 5  # minutes; pool tasks start on multiples of this
HORIZON = timedelta(days=28)
DAYS_PER_BOOST = 2  # a task pushed back this many days counts as one priority level higher
MAX_ATTEMPTS = 4


def round_up(moment: datetime) -> datetime:
    floor = moment.replace(minute=moment.minute - moment.minute % GRID, second=0, microsecond=0)
    return floor if floor == moment else floor + timedelta(minutes=GRID)


def round_down(minutes: int) -> int:
    return minutes - minutes % GRID


def limit_of(task: Task, now: datetime) -> datetime | None:
    """When the user needs it finished. A limit already missed no longer counts."""
    if task.series_id:
        return None  # a routine is skipped on a full day, so it never pushes anything
    limits = [t for t in (task.deadline, task.not_after) if t and t > now]
    return min(limits, default=None)


def in_pool(task: Task) -> bool:
    return task.kind == "task" and task.fixed_start is None and task.status in ("active", "waiting")


def boosted_priority(state: State, task: Task, today: date) -> int:
    """Priority, raised for a task that keeps being pushed back, so that its turn does come."""
    worked = [b.end.date() for b in state.blocks if b.task_id == task.id and b.credit]
    since = max([task.pool_since or today, *worked])
    return min(HIGH, task.priority + max((today - since).days, 0) // DAYS_PER_BOOST)


def under_way(state: State, now: datetime) -> Block | None:
    """The part of a pool task being worked on now."""
    for block in state.blocks:
        if block.state == "planned" and block.start < now < block.end:
            if in_pool(state.tasks[block.task_id]):
                return block
    return None


def cut(state: State, block: Block, at: datetime, settings: Settings) -> int:
    """End a block early, crediting the work done until then. Returns those minutes."""
    elapsed = minutes_between(block.start, at)
    done = min(round_down(settings.work_in(elapsed) if block.work else elapsed), block.effort)
    state.blocks.remove(block)
    if done > 0:
        ended = replace(block, end=at, state="done", credit=done)
        ended.work = done if block.work else None
        state.blocks.append(ended)
    return max(done, 0)


@dataclass
class Result:
    late: set[int] = field(default_factory=set)  # finishing after their limit
    waiting: set[int] = field(default_factory=set)  # without room


def rebuild(
    state: State, now: datetime, settings: Settings, keep_until: datetime | None = None
) -> Result:
    """Lay out the whole pool again.

    The part under way stays, and so do parts starting before `keep_until`.
    """
    state.blocks = [
        b
        for b in state.blocks
        if b.state != "planned" or state.tasks[b.task_id].status in ("active", "waiting")
    ]
    _place_events(state, now)
    kept = _keep(state, now, settings, keep_until or now)
    others = [b for b in state.blocks if b.state != "planned" or not _is_pool(state, b)]
    ready = [t for t in state.tasks.values() if in_pool(t)]

    attempts = [_Layout(state, now, settings, [*others, *kept], ready).fill(first=())]
    # If a limit can't be met, let those tasks choose first, then free up what was settled.
    current = [b for b in kept if b.start < now]
    for pins in (kept, current) if len(current) < len(kept) else (kept,):
        for _ in range(MAX_ATTEMPTS):
            best = min(attempts, key=_Layout.badness)
            if not best.result.late:
                break
            layout = _Layout(state, now, settings, [*others, *pins], ready)
            attempts.append(layout.fill(first=sorted(attempts[-1].result.late), resume=False))
    best = min(attempts, key=_Layout.badness)
    best.take_turns()
    state.blocks = best.blocks
    for task in ready:
        task.status = "waiting" if task.id in best.result.waiting else "active"
    return best.result


def _is_pool(state: State, block: Block) -> bool:
    return in_pool(state.tasks[block.task_id])


def _place_events(state: State, now: datetime) -> None:
    """Give fixed events their time, and lay breaks around them."""
    for task in state.tasks.values():
        if task.kind == "task" and task.fixed_start and task.status == "active":
            need = state.unplanned(task)
            if need > 0:
                end = task.fixed_start + timedelta(minutes=need)
                state.blocks.append(Block(task.id, task.fixed_start, end))
    for task in state.tasks.values():
        if task.kind == "break" and task.status == "active":
            lay_break(state, task, now)


def lay_break(state: State, task: Task, now: datetime) -> None:
    """A break never moves an event, so it takes the time around them."""
    state.blocks = [b for b in state.blocks if b.task_id != task.id]
    cursor, end = task.fixed_start, task.fixed_start + timedelta(minutes=task.duration)
    taken = events(state) + [b for b in state.blocks if b.state == "done"]
    for block in sorted(taken, key=lambda b: b.start):
        if block.end <= cursor or block.start >= end:
            continue
        if block.start > cursor:
            state.blocks.append(Block(task.id, cursor, block.start))
        cursor = block.end
    if cursor < end:
        state.blocks.append(Block(task.id, cursor, end))
    for block in state.blocks_of(task.id):
        if block.end <= now:
            block.state, block.credit = "done", block.minutes


def events(state: State) -> list[Block]:
    """Time taken by fixed events, past or planned."""
    return [
        b
        for b in state.blocks
        if b.state != "missed"
        and state.tasks[b.task_id].fixed_start
        and state.tasks[b.task_id].kind == "task"
    ]


def _keep(state: State, now, settings: Settings, keep_until: datetime) -> list[Block]:
    """Pool blocks that stay, trimmed or dropped if something else now needs their time."""
    kept = []
    taken = sorted(
        (b for b in state.blocks if b.state != "missed" and not _is_pool(state, b)),
        key=lambda b: b.start,
    )
    pause = timedelta(minutes=settings.break_minutes)
    left = {}
    for block in sorted(state.blocks, key=lambda b: b.start):
        if block.state != "planned" or not _is_pool(state, block):
            continue
        task = state.tasks[block.task_id]
        if task.id not in left:
            left[task.id] = state.remaining(task)
        current = block.start < now
        if not current and block.start >= keep_until:
            continue
        # Work on until the next event, stopping early enough for a break if there's time to.
        ends = [b.start - pause if b.start - pause > now else b.start for b in taken]
        ends = [e for e, b in zip(ends, taken, strict=True) if b.end > max(block.start, now)]
        room = min([block.end, *ends]) if current else block.end
        effort = min(block.effort, left[task.id])
        clash = not current and any(
            b.start < block.end + pause and block.start < b.end + _pause_after(state, b, pause)
            for b in taken
        )
        if kept and block.start < kept[-1].end + pause:
            clash = clash or not current
        inside = any(
            opens <= block.start and block.end <= closes
            for opens, closes in settings.windows(block.start.date())
        )
        # An unsplittable task that needs longer now must get one new slot for all of it.
        whole = task.splittable or effort == left[task.id]
        # What was interrupted goes on as one part with what is left of it.
        fits = effort == block.effort and inside and whole and not task.resume
        if clash or effort <= 0 or not (current or fits):
            continue
        if current and task.splittable:
            space = minutes_between(block.start, room)
            effort = min(effort, round_down(settings.work_in(space) if block.work else space))
            if effort <= 0:
                continue
        block = replace(block)
        if block.work:
            block.work = effort
            block.end = block.start + timedelta(minutes=settings.with_rests(effort))
        else:
            block.end = block.start + timedelta(minutes=effort)
        if block.end <= now:
            block.state, block.credit = "done", effort
        left[task.id] -= effort
        kept.append(block)
    return kept


def _pause_after(state: State, block: Block, pause: timedelta) -> timedelta:
    """A meal or other break is itself a pause, so work can follow straight on."""
    return timedelta() if state.tasks[block.task_id].kind == "break" else pause


class _Layout:
    """One attempt at giving every pool task its time."""

    def __init__(self, state: State, now, settings: Settings, blocks: list[Block], ready):
        self.state = state
        self.now = now
        self.settings = settings
        self.blocks = []
        self.busy: dict[date, list[Block]] = defaultdict(list)
        self.windows: dict[date, list] = {}
        self.result = Result()
        self.movable: list[Block] = []  # what take_turns may rearrange
        self.tasks = ready
        for block in blocks:
            self._add(block)
        self.priority = {t.id: boosted_priority(state, t, now.date()) for t in ready}

    def badness(self):
        lost = [self.priority[i] for i in self.result.late]
        return len(lost), sum(lost), len(self.result.waiting)

    # Order

    def _rank(self, task: Task):
        """Smaller goes first: urgent, then the nearest limit, then priority."""
        limit = limit_of(task, self.now)
        wanted = task.wanted and task.wanted > self.now
        if task.urgent:
            return 0, self.now, 0
        if limit:
            # Among equals, one with a time in mind goes first, so the others fit around it.
            return 1, limit, -self.priority[task.id] - (10 if wanted else 0)
        if wanted:
            return 2, task.wanted, 0
        return 3, datetime.max, -self.priority[task.id]

    def _order(self, task: Task):
        # Routines can't overflow to another day, so among equals they go before what can.
        since = task.pool_since or self.now.date()
        return self._rank(task), task.series_id is None, since, task.id

    def fill(self, first=(), resume=True) -> _Layout:
        planned = defaultdict(int)
        for block in self.blocks:
            if block.state == "planned":
                planned[block.task_id] += block.effort
        # `remaining` counts credit in the saved state, and _keep may have just ended a block.
        credit = defaultdict(int)
        for block in self.blocks:
            credit[block.task_id] += block.credit
        needs = {t.id: t.duration - credit[t.id] - planned[t.id] for t in self.tasks}
        for task in self.tasks:
            if task.urgent and needs[task.id] > 0:
                self._place(task, needs.pop(task.id))
        for task in self.tasks:
            if resume and task.resume and needs.get(task.id, 0) > 0 and not planned[task.id]:
                part = self._part(task, needs[task.id], self._lower(task), self._upper(task), True)
                if part:
                    self._add(part)
                    needs[task.id] -= part.effort
        order = sorted(self.tasks, key=self._order)
        order.sort(key=lambda t: t.id not in first)
        for task in order:
            if needs.get(task.id, 0) > 0:
                self._place(task, needs[task.id])
        for task in self.tasks:
            limit = limit_of(task, self.now)
            ends = [b.end for b in self.blocks if b.task_id == task.id and b.state == "planned"]
            if limit and ends and max(ends) > limit:
                self.result.late.add(task.id)  # a part that was kept can be late too
        return self

    # Placing

    def _add(self, block: Block) -> None:
        self.blocks.append(block)
        if block.state == "missed" or block.end <= block.start:
            return
        day = block.start.date()
        while day_start(day) < block.end:
            self.busy[day].append(block)
            self.busy[day].sort(key=lambda b: b.start)
            day += timedelta(days=1)

    def _remove(self, block: Block) -> None:
        self.blocks = [b for b in self.blocks if b is not block]
        for day in self.busy:
            self.busy[day] = [b for b in self.busy[day] if b is not block]

    def _lower(self, task: Task) -> datetime:
        return max(self.now, task.not_before or self.now)

    def _upper(self, task: Task) -> datetime:
        if task.series_id:
            return task.not_after or day_end(
                task.occurrence
            )  # a routine never moves to another day
        ends = [t for t in (task.deadline, task.not_after) if t and t > self.now]
        return min(ends, default=self._lower(task) + HORIZON)

    def _place(self, task: Task, need: int) -> None:
        lower, upper = self._lower(task), self._upper(task)
        if task.wanted and task.wanted > self.now:
            # Later the same day if possible, then earlier that day.
            day = task.wanted.date()
            for start in (task.wanted, max(self.now, day_start(day))):
                if self._fit(task, need, start, min(day_end(day), upper), True):
                    return
            lower = max(lower, day_start(day))
        limit = limit_of(task, self.now)
        for apart in (True, False) if limit or task.urgent else (True,):
            if self._fit(task, need, lower, upper, apart):
                return
        if limit and self._fit(task, need, lower, lower + HORIZON, True):
            self.result.late.add(task.id)
            return
        self.result.waiting.add(task.id)
        if limit:
            self.result.late.add(task.id)

    def _fit(self, task: Task, need: int, lower, upper, apart: bool) -> bool:
        """Put all of it into free time, or none of it."""
        added = []
        while need > 0:
            part = self._part(task, need, lower, upper, apart)
            if not part:
                for block in added:
                    self._remove(block)
                return False
            self._add(part)
            added.append(part)
            need -= part.effort
        self.movable += added
        return True

    def _part(self, task: Task, need: int, lower, upper, apart: bool) -> Block | None:
        """The earliest part of the task that some free time has room for."""
        rounds = task.splittable and need > self.settings.round_minutes
        for start, end in self._free(task, lower, upper, apart):
            room = minutes_between(start, end)
            work = self._size(task, need, self.settings.work_in(room) if rounds else room)
            if work:
                length = self.settings.with_rests(work) if rounds else work
                return Block(
                    task.id,
                    start,
                    start + timedelta(minutes=length),
                    work=work if rounds else None,
                )
        return None

    def _size(self, task: Task, need: int, room: int) -> int:
        """Minutes of work to do in one part, or 0 if this isn't enough room."""
        if not task.splittable:
            return need if room >= need else 0
        longest = task.max_chunk or self.settings.longest_part_minutes
        shortest = min(self.settings.shortest_part_minutes, longest)
        if need <= longest and room >= need:
            return need
        if need < 2 * shortest:
            if need <= longest:
                return 0
            half = round_down(need // 2 + GRID - 1)
            return half if room >= half else 0
        part = round_down(min(room, longest, need - shortest))
        return part if part >= shortest else 0

    def _free(self, task: Task, lower, upper, apart: bool) -> Iterator[tuple]:
        """Free stretches the task could use, earliest first."""
        day = lower.date()
        while day_start(day) < upper:
            if day not in self.windows:
                self.windows[day] = self.settings.windows(day)
            for start, end in self.windows[day]:
                start, end = max(start, lower), min(end, upper)
                if task.after:
                    start = max(start, datetime.combine(day, task.after))
                if task.before:
                    end = min(end, datetime.combine(day, task.before))
                yield from self._gaps(task, day, round_up(start), end, apart)
            day += timedelta(days=1)

    def _is_break(self, block: Block) -> bool:
        return self.state.tasks[block.task_id].kind == "break"

    def _gaps(self, task: Task, day: date, cursor: datetime, end: datetime, apart: bool):
        for block in self.busy[day]:
            other = self.state.tasks[block.task_id]
            pause = self.settings.break_minutes
            if apart and task.demand == other.demand == HIGH and task.id != other.id:
                pause = max(pause, self.settings.recovery_minutes)
            pause = timedelta(minutes=pause)
            opens = block.end + _pause_after(self.state, block, pause)
            if any(self._is_break(b) and block.end <= b.start < opens for b in self.busy[day]):
                opens = block.end  # the user took a break of their own
            if opens <= cursor:
                continue
            if min(end, block.start - pause) > cursor:
                yield cursor, min(end, block.start - pause)
            cursor = round_up(opens)
        if cursor < end:
            yield cursor, end

    # Taking turns

    def take_turns(self) -> None:
        """Within a day, let equal tasks alternate instead of finishing the first one first.

        What fits on each day is already decided, so a day where turns don't fit stays as it was.
        """
        days = defaultdict(list)
        for block in self.movable:
            task = self.state.tasks[block.task_id]
            if not (task.urgent or task.wanted):
                days[block.start.date()].append(block)
        for day, blocks in days.items():
            groups = defaultdict(lambda: defaultdict(int))
            for block in blocks:
                task = self.state.tasks[block.task_id]
                groups[self._rank(task)][task.id] += block.effort
            has_turns = any(
                len(group) > 1 and len([b for b in blocks if b.task_id in group]) > len(group)
                for group in groups.values()
            )
            # A part already done or under way was a turn too.
            had = defaultdict(int)
            for block in self.busy[day]:
                if not any(block is b for b in blocks):
                    had[block.task_id] += 1
            behind = any(had[i] for group in groups.values() if len(group) > 1 for i in group)
            if has_turns or behind:
                self._retry_day(day, blocks, groups, had)

    def _retry_day(self, day: date, blocks: list[Block], groups, had) -> None:
        for block in blocks:
            self._remove(block)
        added = []
        for rank in sorted(groups):
            needs = groups[rank]
            while needs:
                task = min(
                    (self.state.tasks[i] for i in needs), key=lambda t: (had[t.id], self._order(t))
                )
                upper = day_end(day)
                if task.id not in self.result.late:
                    upper = min(upper, self._upper(task))
                lower = max(self._lower(task), day_start(day))
                part = None
                if lower < upper:
                    part = self._part(task, needs[task.id], lower, upper, True)
                if not part:
                    for block in added:
                        self._remove(block)
                    for block in blocks:
                        self._add(block)
                    return
                self._add(part)
                added.append(part)
                had[task.id] += 1
                needs[task.id] -= part.effort
                if needs[task.id] <= 0:
                    del needs[task.id]
