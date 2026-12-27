"""Thousands of random changes, checking after each one that no rule was broken."""

import contextlib
import copy
import os
import random
from datetime import date, time, timedelta

import pytest

from donna.calendar import Change, Problem, open_break
from donna.model import HIGH, LOW, MEDIUM, Series, day_start, minutes_between
from donna.scheduler import in_pool, limit_of, rebuild
from donna.store import Store

SEEDS = int(os.environ.get("DONNA_MESSY_DAYS", 150))
FIRST = int(os.environ.get("DONNA_MESSY_FROM", 0))  # to try schedules not tried before
STEPS = 40


def check_rules(world):
    state, now = world.state, world.now
    settings = world.settings.on(state)
    pause = timedelta(minutes=settings.break_minutes)
    blocks = sorted((b for b in state.blocks if b.state != "missed"), key=lambda b: b.start)
    for a, b in zip(blocks, blocks[1:], strict=False):
        assert a.end <= b.start, "two blocks overlap"
        first, second = state.tasks[a.task_id], state.tasks[b.task_id]
        if in_pool(second) and b.start > now and b.state == "planned" and first.kind != "break":
            assert b.start - a.end >= pause, "no break before a task"
        if in_pool(first) and a.start > now and a.state == "planned":
            assert b.start - a.end >= pause, "no break after a task"

    for block in state.blocks:
        assert block.end > block.start
        assert block.state != "planned" or block.end > now
        assert block.state == "planned" or block.end <= now
        if block.work:
            assert block.effort <= block.minutes
    for task in state.tasks.values():
        planned = state.blocks_of(task.id, "planned")
        assert state.remaining(task) >= 0 or task.status == "done"
        if task.status in ("parked", "done", "cancelled", "skipped"):
            assert not planned
            continue
        if task.kind == "break":
            continue
        unplanned = state.unplanned(task)
        if task.status == "waiting":
            assert unplanned > 0
        else:
            assert unplanned == 0, "some work was lost"
        if task.fixed_start:
            assert [b.start for b in planned] == [task.fixed_start], "a fixed event moved"
            continue
        ahead = [b for b in planned if b.start >= now]
        if not task.splittable:
            assert len(planned) <= 1, "an unsplittable task was split"
        for block in ahead:
            day = block.start.date()
            windows = settings.windows(day)
            assert any(s <= block.start and block.end <= e for s, e in windows), "outside hours"
            assert not task.after or block.start.time() >= task.after
            assert not task.before or block.end <= day_start(day).replace(
                hour=task.before.hour, minute=task.before.minute
            )
            if task.splittable:
                longest = task.max_chunk or settings.longest_part_minutes
                assert block.effort <= longest
                shortest = min(settings.shortest_part_minutes, longest)
                # A tight maximum can leave a remainder that only fits as two smaller parts.
                assert len(ahead) == 1 or block.effort >= shortest or longest < 2 * shortest
                assert block.minutes == settings.with_rests(block.effort)
            if task.series_id:
                assert day == task.not_before.date(), "a routine left its day"


def check_limits(world):
    """Right after a change, no more limits are missed than a fresh attempt would miss."""
    state, now = world.state, world.now
    missed = {
        t.id
        for t in state.tasks.values()
        if in_pool(t)
        and (limit := limit_of(t, now))
        and any(b.end > limit for b in state.blocks_of(t.id, "planned"))
    }
    soon = now + timedelta(minutes=30)
    fresh = rebuild(copy.deepcopy(state), now, world.settings.on(state), keep_until=soon)
    assert len(missed) <= len(fresh.late), "a limit was missed without need"


def random_task(world, rng):
    values = {
        "priority": rng.choice([LOW, MEDIUM, HIGH]),
        "demand": rng.choice([LOW, MEDIUM, HIGH]),
        "splittable": rng.random() < 0.7,
    }
    kind = rng.random()
    day = world.now.date() + timedelta(days=rng.randint(0, 2))
    if kind < 0.2:
        values["fixed_start"] = day_start(day) + timedelta(minutes=5 * rng.randint(96, 260))
        if values["fixed_start"] < world.now:
            return None
    elif kind < 0.35:
        values["deadline"] = world.now + timedelta(hours=rng.randint(3, 72))
    elif kind < 0.45:
        values["not_before"] = day_start(day)
        values["not_after"] = day_start(day) + timedelta(days=1)
    if "fixed_start" in values and rng.random() < 0.3:  # "at 5, but movable"
        values["wanted"] = values.pop("fixed_start")
    if kind >= 0.2 and rng.random() < 0.25:
        values["after"] = time(rng.randint(10, 17))
    if rng.random() < 0.15 and values["splittable"]:
        values["max_chunk"] = rng.choice([25, 40, 60])
    return values


def act(world, rng, step):
    """One thing that happens on a messy day. Only being asked to can move a fixed task."""
    fixed = {t.id: t.fixed_start for t in world.state.tasks.values() if t.fixed_start}
    already = len(world.asker.asked)
    changed = _act(world, rng, step)
    offers = [
        question
        for question, options in world.asker.asked[already:]
        if any("pre-emptive" in option for option in options or [])
    ]
    for task_id, start in fixed.items():
        task = world.state.tasks.get(task_id)
        if task is None or task_id == changed or task.kind != "task":
            continue
        if task.fixed_start is None and any(task.title in question for question in offers):
            continue  # the user chose that
        assert task.fixed_start == start, "a fixed task was moved"
        planned = world.state.blocks_of(task_id, "planned")
        assert all(b.start == start for b in planned), "a fixed task was moved or split"


def _act(world, rng, step):
    active = [t for t in world.state.tasks.values() if t.status in ("active", "waiting")]
    tasks = [t for t in active if t.kind == "task"]
    started = [
        b.task_id
        for b in world.state.blocks
        if b.start < world.now
        and b.state != "missed"
        and world.state.tasks[b.task_id].kind == "task"
        and world.state.tasks[b.task_id].status in ("active", "done", "waiting")
    ]
    roll = rng.random()
    if roll < 0.3 or not tasks:
        values = random_task(world, rng)
        if values is not None:
            urgent = "fixed_start" not in values and rng.random() < 0.1
            world.add(f"T{step}", rng.randrange(5, 300, 5), urgent=urgent, **values)
    elif roll < 0.5:
        world.do("pause", "Lunch", rng.choice([None, 7, 20, 40, 95]))
    elif roll < 0.62:
        world.do("back")
    elif roll < 0.72:
        world.do("lose_time", world.now - timedelta(minutes=rng.randint(10, 300)))
    elif roll < 0.78 and started:
        world.do("missed", rng.choice(started), fraction=rng.choice([0, 0, 0.5]))
    elif roll < 0.84:
        world.do("done", rng.choice(tasks).id)
    elif roll < 0.86:
        start = world.now + timedelta(minutes=rng.randint(0, 600))
        end = start + timedelta(minutes=rng.randint(30, 900))
        world.do("clear", start, end, under_way=rng.random() < 0.3)
    elif roll < 0.88:
        world.do("cancel", rng.choice(tasks).id)
    elif roll < 0.95:
        change = rng.choice(
            [
                Change(extra=30),
                Change(duration=90),
                Change(priority=HIGH),
                Change(after=time(15)),
                Change(day=world.now.date() + timedelta(days=1)),
                Change(max_part=60),
                Change(movable=True),
            ]
        )
        task_id = rng.choice(tasks + [world.state.tasks[i] for i in started]).id
        world.do("change", task_id, change)
        return task_id
    elif roll < 0.97:
        world.do("work_until", day_start(world.now.date()) + timedelta(hours=rng.randint(17, 24)))
    else:
        days = sorted(rng.sample(range(7), rng.randint(1, 7)))
        series = Series(
            0,
            f"R{step}",
            days,
            world.now.date(),
            start=rng.choice([None, time(18)]),
            duration=30,
            until=date(2027, 1, 6),
        )
        world.do("add_series", series)


@pytest.mark.parametrize("seed", range(FIRST, FIRST + SEEDS))
def test_messy_days_break_no_rule(world, seed):
    rng = random.Random(seed)
    if seed % 3 == 0:
        world.settings.hours[2] = []
        world.settings.hours[1] = [(time(10), time(13)), (time(15), time(20))]
    for step in range(STEPS):
        world.asker.answers = [rng.choice([0, 0, 1, None]) for _ in range(9)]
        with contextlib.suppress(Problem):
            before = copy.deepcopy(world.state)
            act(world, rng, step)
            if world.state != before:
                check_limits(world)
        world.now += timedelta(minutes=rng.choice([0, 0, 3, 17, 40, 95, 200]))
        world.calendar()  # brings it up to date, as every command does
        check_rules(world)
        away = open_break(world.state)
        if away:
            ahead = [b for b in world.state.blocks if b.state == "planned" and b.start < world.now]
            assert all(
                b.task_id == away.id or world.state.tasks[b.task_id].fixed_start for b in ahead
            )
    assert minutes_between(world.at(0), world.now) >= 0


@pytest.mark.parametrize("seed", range(FIRST + 500_000, FIRST + 500_000 + max(SEEDS // 5, 1)))
def test_messy_days_through_the_server(seed, tmp_path):
    """The same rules hold for forms and buttons, and a preview never changes anything."""
    from test_server import Client

    rng = random.Random(seed)
    client = Client(tmp_path / "donna.db")
    for step in range(25):
        client.rig.now += timedelta(minutes=rng.choice([0, 5, 20, 45, 120]))
        plan = client.plan(days=3)
        tasks = [b["task"] for d in plan["days"] for b in d["blocks"] if b["when"] != "past"]
        tasks = [t for t in tasks if t["kind"] == "task"]
        body = _button(rng, client.rig.now, tasks, step)
        if body["action"] in ("add", "edit", "move", "pin", "unpin", "cancel", "more", "done"):
            before = Store(client.path).load()
            client.post("preview", {"change": body, "days": 2})
            assert Store(client.path).load() == before, "a preview changed something"
        reply = client.post("do", body)
        while reply["status"] == "question":
            options = reply["question"]["options"]
            answer = rng.choice([None, *range(len(options))]) if options else None
            reply = client.post("answer", {"id": reply["question"]["id"], "answer": answer})
        now, state = client.rig.now, Store(client.path).load()
        planned = sorted(
            (b for b in state.blocks if b.state == "planned"), key=lambda b: (b.start, b.end)
        )
        for one, two in zip(planned, planned[1:], strict=False):
            assert one.end <= two.start, f"overlap after {body}"
        for task in state.tasks.values():
            if task.kind == "task" and task.status == "active":
                assert state.unplanned(task) == 0, f"{task.title} lost time after {body}"
                if task.fixed_start:
                    starts = {b.start for b in state.blocks_of(task.id, "planned")}
                    assert starts <= {task.fixed_start}, f"a fixed task moved after {body}"
        assert client.plan()["now"] == now.isoformat(timespec="minutes")


def _button(rng, now, tasks, step):
    roll = rng.random()
    day = (now + timedelta(days=rng.randint(0, 2))).date()
    clock = f"{rng.randint(8, 20):02}:{rng.choice([0, 15, 30, 45]):02}"
    if roll < 0.4 or not tasks:
        form = {"title": f"T{step}", "minutes": rng.randrange(10, 300, 5)}
        form["priority"], form["load"] = rng.randint(1, 3), rng.randint(1, 3)
        form["split"] = rng.random() < 0.8
        if rng.random() < 0.3:
            form["date"] = day.isoformat()
        if rng.random() < 0.4:
            form["time"], form["fixed"] = clock, rng.random() < 0.6
        if rng.random() < 0.15:
            form["repeat"] = rng.sample(range(7), 3)
        if rng.random() < 0.15:
            form["deadline_date"] = (day + timedelta(days=1)).isoformat()
        return {"action": "add", "tasks": [form]}
    task = rng.choice(tasks)
    if roll < 0.55:
        return {"action": "move", "id": task["id"], "to": f"{day}T{clock}"}
    if roll < 0.7:
        change = rng.choice(
            [
                {"minutes": rng.randrange(10, 300, 5)},
                {"title": "Renamed"},
                {"fixed": True, "time": clock},
                {"fixed": False, "time": None},
                {"after": "14:00"},
                {"priority": 3, "split": False},
                {"date": day.isoformat()},
                {"date": None},
            ]
        )
        return {
            "action": "edit",
            "id": task["id"],
            "set": change,
            "every": bool(task["series"]) and rng.random() < 0.3,
        }
    if roll < 0.78:
        return {"action": "unpin" if task["fixed"] else "pin", "id": task["id"]}
    action = rng.choice(["cancel", "done", "missed", "more", "break", "back", "undo"])
    minutes = rng.choice([10, 30]) if action in ("more", "break") else None
    return {"action": action, "id": task["id"], "minutes": minutes}
