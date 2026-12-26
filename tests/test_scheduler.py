import contextlib
import random
from datetime import timedelta

import pytest

from donna.calendar import Change, Problem, refresh
from donna.model import HIGH, LOW, MEDIUM


def fill(world, day, title="Class", **values):
    """Fix a task over the whole of a day's available hours."""
    return world.add(title, 720, fixed_start=world.at(day), **values)


def test_a_task_gets_the_first_free_slot(world):
    world.add("Read")
    assert world.times("Read") == ["Mon 09:00-10:00"]


def test_tasks_have_a_gap_between_them(world):
    world.add("Read")
    world.add("Write")
    assert world.times("Write") == ["Mon 10:10-11:10"]


def test_nothing_is_planned_outside_available_hours(world):
    world.now = world.at(0, 20, 30)
    world.add("Read")
    assert world.times("Read") == ["Tue 09:00-10:00"]


def test_slack_is_kept_free(world):
    # 12 hours free, 30% protected, so at most 504 minutes can be planned.
    world.add("Long", 480)
    world.add("Short", 30)
    assert world.times("Short") == ["Tue 09:00-09:30"]


def test_fixed_tasks_displace_flexible_ones(world):
    world.add("Read")
    world.add("Dentist", fixed_start=world.at(0, 9, 30))
    assert world.times("Dentist") == ["Mon 09:30-10:30"]
    assert world.times("Read") == ["Mon 10:40-11:40"]
    assert world.moved() == ["Read"]


def test_fixed_tasks_may_sit_outside_available_hours(world):
    world.add("Party", 120, fixed_start=world.at(0, 23))
    assert world.times("Party") == ["Mon 23:00-01:00"]


def test_a_split_happens_when_no_whole_slot_exists(world):
    world.add("Class", 240, fixed_start=world.at(0, 11))
    world.add("Work", 240, fixed_start=world.at(0, 17))
    world.add("Essay", 150, deadline=world.at(0, 21))
    blocks = world.state.blocks_of(3)
    assert len(blocks) == 2
    assert sum(b.minutes for b in blocks) == 150
    assert min(b.minutes for b in blocks) >= 25


def test_an_unsplittable_task_is_never_split(world):
    world.add("Class", 240, fixed_start=world.at(0, 11))
    world.add("Work", 240, fixed_start=world.at(0, 17))
    task = world.add("Essay", 150, deadline=world.at(0, 21), splittable=False)
    assert task is None  # it asked, and nobody answered
    assert "There isn't room for Essay" in world.asker.asked[0][0]


def test_demanding_tasks_get_a_break_between_them(world):
    world.add("Physics", demand=HIGH)
    world.add("Maths", demand=HIGH)
    assert world.times("Maths") == ["Mon 10:30-11:30"]


def test_a_light_task_can_fill_the_break(world):
    world.add("Physics", demand=HIGH)
    world.add("Maths", demand=HIGH)
    world.add("Email", 10, demand=LOW)
    assert world.times("Email") == ["Mon 10:10-10:20"]


def test_a_new_fixed_demanding_task_pushes_a_demanding_neighbour_away(world):
    world.add("Physics", demand=HIGH)
    world.add("Exam", fixed_start=world.at(0, 10, 10), demand=HIGH)
    assert world.times("Physics") == ["Mon 11:40-12:40"]


def test_the_break_is_given_up_only_for_a_deadline_and_reported(world):
    world.settings.slack_percent = 0
    world.add("Work", 590, fixed_start=world.at(0, 11, 10))
    world.add("Physics", demand=HIGH, deadline=world.at(0, 11))
    world.add("Maths", 50, demand=HIGH, deadline=world.at(0, 11))
    assert world.times("Physics") == ["Mon 09:00-10:00"]
    assert world.times("Maths") == ["Mon 10:10-11:00"]
    assert "back to back" in world.outcome.notes[0]


def test_a_deadline_moves_a_task_that_can_wait(world):
    world.now = world.at(0, 6)
    world.add("Tidy", 480)
    world.add("Essay", 300, deadline=world.at(0, 21))
    assert world.times("Essay")[0].startswith("Mon")
    assert world.times("Tidy")[0].startswith("Tue")
    assert world.moved() == ["Tidy"]


def test_only_what_is_needed_moves(world):
    world.now = world.at(0, 6)
    for title in ("One", "Two", "Three", "Four"):
        world.add(title, 120)
    world.add("Essay", 120, deadline=world.at(0, 21))
    assert len(world.moved()) == 1


def test_tasks_starting_soon_are_left_alone(world):
    world.now = world.at(0, 8)
    world.add("Soon", 120)
    world.add("Later", 360)
    world.add("Essay", 120, deadline=world.at(0, 21))
    assert world.moved() == ["Later"]


def test_a_deadline_can_move_something_starting_soon_if_nothing_else_works(world):
    world.settings.slack_percent = 0
    fill(world, 0)
    world.now = world.at(1, 8, 30)
    world.add("Soon", 120)
    world.add("Essay", 120, deadline=world.at(1, 11), splittable=False)
    assert world.times("Essay") == ["Tue 09:00-11:00"]
    assert world.moved() == ["Soon"]


def test_priority_wins_the_earlier_day(world):
    world.now = world.at(0, 6)
    world.add("Tidy", 480, priority=LOW)
    world.add("Portfolio", 480, priority=HIGH)
    assert world.times("Portfolio")[0].startswith("Mon")
    assert world.times("Tidy")[0].startswith("Tue")


def test_equal_priority_does_not_move_anything(world):
    world.now = world.at(0, 6)
    world.add("Tidy", 480)
    world.add("Portfolio", 480)
    assert world.moved() == []
    assert world.times("Portfolio")[0].startswith("Tue")


def test_a_deadline_beats_priority(world):
    world.now = world.at(0, 6)
    world.add("Rent", 480, priority=LOW, deadline=world.at(0, 21))
    world.add("Portfolio", 480, priority=HIGH)
    assert world.times("Rent")[0].startswith("Mon")


# Interruptions


def test_an_urgent_task_cuts_into_the_current_one(world):
    world.add("Read", 120)
    world.now = world.at(0, 10)
    world.add("Call", 30, urgent=True)
    assert world.times("Call") == ["Mon 10:00-10:30"]
    assert world.times("Read") == ["Mon 09:00-10:00", "Mon 10:40-11:40"]


def test_an_urgent_task_waits_for_an_unbreakable_one(world):
    world.add("Exam prep", 120, splittable=False)
    world.now = world.at(0, 10)
    world.add("Call", 30, urgent=True)
    assert world.times("Call") == ["Mon 11:10-11:40"]
    assert world.moved() == []


def test_an_urgent_task_works_around_fixed_ones(world):
    world.add("Class", fixed_start=world.at(0, 9, 30))
    world.add("Report", 60, urgent=True)
    assert world.times("Class") == ["Mon 09:30-10:30"]
    assert world.times("Report") == ["Mon 10:40-11:40"]


def test_a_deadline_cuts_in_when_nothing_else_works(world):
    world.settings.slack_percent = 0
    world.add("Read", 300)
    world.now = world.at(0, 10)
    world.add("Form", 60, deadline=world.at(0, 11, 30), splittable=False)
    assert world.times("Form") == ["Mon 10:00-11:00"]
    assert world.times("Read") == ["Mon 09:00-10:00", "Mon 11:10-15:10"]


# Clashes


def test_a_clash_suggests_leaving_out_the_least_important_task(world):
    world.now = world.at(0, 6)
    world.add("Tidy", 480, priority=LOW, deadline=world.at(0, 21))
    world.asker.answers = [0]
    world.add("Essay", 300, priority=HIGH, deadline=world.at(0, 21))
    _, options = world.asker.asked[0]
    assert options[0] == "Leave Tidy unscheduled"
    assert options[-1] == "Don't add it"
    assert world.times("Essay")
    assert world.times("Tidy") == []


def test_only_the_user_can_give_up_slack(world):
    world.asker.answers = ["protected free time"]
    world.add("Essay", 600, deadline=world.at(0, 21))
    assert len(world.asker.asked) == 1
    assert world.times("Essay") == ["Mon 09:00-19:00"]


def test_a_clash_can_be_settled_by_finishing_late(world):
    fill(world, 0)
    world.asker.answers = ["later"]
    world.add("Essay", 60, deadline=world.at(0, 21))
    assert world.times("Essay") == ["Tue 09:00-10:00"]


def test_no_answer_leaves_everything_alone(world):
    fill(world, 0)
    before = world.state
    assert world.add("Essay", 60, deadline=world.at(0, 21)) is None
    assert world.state is before


def test_two_fixed_tasks_never_overlap(world):
    world.add("Dentist", fixed_start=world.at(0, 15))
    assert world.add("Haircut", fixed_start=world.at(0, 15, 30)) is None
    world.asker.answers = ["Move Dentist"]
    world.add("Haircut", fixed_start=world.at(0, 15, 30))
    assert world.times("Haircut") == ["Mon 15:30-16:30"]
    assert world.times("Dentist") == ["Mon 09:00-10:00"]


# Every rule at once


def check_rules(world, fixed):
    state, settings = world.state, world.settings
    blocks = sorted((b for b in state.blocks if b.state != "missed"), key=lambda b: b.start)
    for a, b in zip(blocks, blocks[1:], strict=False):
        assert a.end <= b.start, "blocks overlap"
    for task_id, start in fixed.items():
        task = state.tasks[task_id]
        if task.status == "active" and task.fixed_start:
            assert state.blocks_of(task_id)[0].start == start, "a fixed task moved"
    for task in state.tasks.values():
        planned = [b for b in state.blocks_of(task.id, "planned") if not b.interrupted]
        if task.status == "parked":
            assert not planned
            continue
        if task.status != "active":
            continue
        assert state.unplanned(task) == 0, "some of the task has no slot"
        if task.fixed_start:
            continue
        if not task.splittable:
            whole = [b for b in state.blocks_of(task.id) if b.state != "missed"]
            assert len(whole) <= 1, "an unsplittable task was split"
        if task.deadline and task.deadline > world.now and not task.late_ok:
            assert all(b.end <= task.deadline for b in planned), "a deadline was missed quietly"
        for block in planned:
            windows = settings.windows(block.start.date())
            assert any(s <= block.start and block.end <= e for s, e in windows)


@pytest.mark.parametrize("seed", range(60))
def test_rules_hold_through_random_use(world, seed):
    rng = random.Random(seed)
    fixed = {}
    for step in range(25):
        world.asker.answers = [rng.choice([0, 0, 1, None]) for _ in range(8)]
        roll = rng.random()
        active = [t for t in world.state.tasks.values() if t.status == "active"]
        started = [
            b.task_id
            for b in world.state.blocks
            if b.start < world.now
            and b.state != "missed"
            and world.state.tasks[b.task_id].status != "cancelled"
        ]
        if roll < 0.6 or not active:
            values = {
                "priority": rng.choice([LOW, MEDIUM, HIGH]),
                "demand": rng.choice([LOW, MEDIUM, HIGH]),
                "splittable": rng.random() < 0.7,
            }
            kind = rng.random()
            if kind < 0.3:
                hour = rng.randint(9, 19)
                values["fixed_start"] = world.at(rng.randint(0, 4), hour)
                if values["fixed_start"] < world.now:
                    continue
            elif kind < 0.7:
                values["deadline"] = world.now + timedelta(hours=rng.randint(3, 72))
            task = world.add(f"T{step}", rng.randrange(15, 300, 5), urgent=kind > 0.95, **values)
            if task and task.fixed_start:
                fixed[task.id] = task.fixed_start
        elif roll < 0.7:
            world.do("cancel", rng.choice(active).id)
        elif roll < 0.8 and started:
            task_id = rng.choice(started)
            fixed.pop(task_id, None)
            world.do("missed", task_id, fraction=rng.choice([0, 0, 0.5]))
        elif roll < 0.85:
            with contextlib.suppress(Problem):
                world.do("change", rng.choice(active).id, Change(extra=30))
        else:
            world.now += timedelta(minutes=rng.randrange(7, 200))
            refresh(world.state, world.now, world.settings)
        # Moving a fixed task aside is allowed when the user picks it.
        fixed = {i: s for i, s in fixed.items() if world.state.tasks[i].fixed_start}
        check_rules(world, fixed)
