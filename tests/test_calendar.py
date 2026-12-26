from datetime import date, time

import pytest

from donna.calendar import Change, Problem, refresh
from donna.model import HIGH, Series


def gym(**values):
    values = {"days": [0, 2, 4], "start": time(18), "duration": 60, **values}
    return Series(0, "Gym", start_date=date(2026, 12, 28), **values)


# Done and missed


def test_a_past_task_counts_as_done(world):
    task = world.add("Read")
    world.now = world.at(0, 12)
    refresh(world.state, world.now, world.settings)
    assert world.state.tasks[task.id].status == "done"


def test_a_missed_task_gets_the_next_slot(world):
    task = world.add("Read")
    world.now = world.at(0, 12)
    world.do("missed", task.id)
    assert world.times("Read") == ["Mon 12:00-13:10"]


def test_a_half_done_task_keeps_only_what_is_left(world):
    task = world.add("Read", 120)
    world.now = world.at(0, 12)
    world.do("missed", task.id, fraction=0.5)
    left = world.state.blocks_of(task.id, "planned")
    assert [b.effort for b in left] == [60]
    assert world.state.tasks[task.id].misses == 0


def test_the_time_left_can_be_given_in_minutes(world):
    task = world.add("Read", 60)
    world.now = world.at(0, 12)
    world.do("missed", task.id, remaining=90)
    assert [b.effort for b in world.state.blocks_of(task.id, "planned")] == [90]


def test_a_task_that_has_not_started_cannot_be_missed(world):
    task = world.add("Read", fixed_start=world.at(0, 15))
    with pytest.raises(Problem, match="hasn't started"):
        world.do("missed", task.id)


def test_missing_a_passed_deadline_still_finds_a_slot(world):
    task = world.add("Form", deadline=world.at(0, 11))
    world.now = world.at(0, 12)
    world.do("missed", task.id)
    assert world.times("Form") == ["Mon 12:00-13:10"]
    assert "deadline has passed" in world.outcome.notes[0]


def miss_three_times(world, minutes=120):
    task = world.add("Essay", minutes)
    for _ in range(3):
        world.now = world.state.blocks_of(task.id, "planned")[-1].end
        world.do("missed", task.id)
    return world.state.tasks[task.id]


def test_three_misses_offer_help(world):
    world.asker.answers = ["Shrink"]
    task = miss_three_times(world)
    assert len(world.asker.asked) == 1
    assert world.state.remaining(task) == 60
    assert task.misses == 0


def test_three_misses_can_split_the_task(world):
    world.asker.answers = ["Split"]
    task = miss_three_times(world)
    planned = world.state.blocks_of(task.id, "planned")
    assert [b.effort for b in planned] == [40, 40, 40]


def test_three_misses_can_drop_the_task(world):
    world.asker.answers = ["Drop"]
    task = miss_three_times(world)
    assert task.status == "cancelled"
    assert world.state.blocks_of(task.id, "planned") == []


def test_no_answer_after_three_misses_keeps_the_task(world):
    task = miss_three_times(world)
    assert [b.effort for b in world.state.blocks_of(task.id, "planned")] == [120]


def test_finishing_early_frees_the_rest(world):
    task = world.add("Read", 120)
    world.now = world.at(0, 9, 30)
    world.do("done", task.id)
    assert world.times("Read") == ["Mon 09:00-09:30"]


# Cancelling


def test_cancelling_a_task_under_way_removes_all_of_it(world):
    task = world.add("Exercise", fixed_start=world.at(0, 19))
    world.now = world.at(0, 19, 14)
    world.do("cancel", task.id)
    assert world.times("Exercise") == []
    world.add("Call", 30, fixed_start=world.now)  # its time is free again
    assert world.asker.asked == []


def test_cancelling_for_something_else_under_way_leaves_no_trace(world):
    world.add("Exercise", fixed_start=world.at(0, 19))
    world.now = world.at(0, 19, 14)
    world.asker.answers = ["Cancel Exercise"]
    world.add("Call", 30, fixed_start=world.now)
    assert world.times("Exercise") == []
    assert world.times("Call") == ["Mon 19:14-19:44"]


# Changes


def test_a_task_can_move_to_a_time(world):
    task = world.add("Read")
    world.do("change", task.id, Change(start=time(18)))
    assert world.times("Read") == ["Mon 18:00-19:00"]


def test_a_task_can_move_to_a_day(world):
    task = world.add("Dentist", fixed_start=world.at(0, 15))
    world.do("change", task.id, Change(day=date(2026, 12, 30)))
    assert world.times("Dentist") == ["Wed 15:00-16:00"]


def test_a_flexible_task_moved_to_a_day_stays_on_it(world):
    task = world.add("Read")
    world.do("change", task.id, Change(day=date(2026, 12, 30), after=time(17)))
    assert world.times("Read") == ["Wed 17:00-18:10"]


def test_moving_into_the_past_is_refused(world):
    task = world.add("Read", fixed_start=world.at(0, 15))
    with pytest.raises(Problem, match="already passed"):
        world.do("change", task.id, Change(start=time(8)))


def test_running_over_pushes_the_next_task_back(world):
    task = world.add("Read")
    world.add("Write")
    world.now = world.at(0, 9, 30)
    world.do("change", task.id, Change(extra=30))
    assert world.times("Read") == ["Mon 09:00-10:50"]
    assert world.times("Write") == ["Mon 11:05-12:15"]


def test_changing_priority_clears_the_doubt_and_moves_nothing(world):
    task = world.add("Read", guesses=["priority"])
    world.do("change", task.id, Change(priority=HIGH))
    assert world.outcome.task.guesses == []
    assert world.times("Read") == ["Mon 09:00-10:10"]


def test_a_task_left_out_comes_back_when_given_a_day(world):
    task = world.add("Read")
    world.state.tasks[task.id].status = "parked"
    world.state.blocks.clear()
    world.do("change", task.id, Change(day=date(2026, 12, 29)))
    assert world.times("Read") == ["Tue 09:00-10:10"]


# Repeats


def test_a_repeat_fills_the_next_four_weeks(world):
    world.do("add_series", gym())
    assert world.times("Gym")[:3] == ["Mon 18:00-19:00", "Wed 18:00-19:00", "Fri 18:00-19:00"]
    assert len(world.times("Gym")) == 13


def test_a_flexible_repeat_lands_once_on_each_day(world):
    world.do("add_series", gym(days=list(range(7)), start=None, duration=30))
    days = [b.start.date() for b in world.state.blocks]
    assert len(days) == len(set(days)) == 29


def test_a_missed_repeat_is_skipped_not_moved(world):
    world.do("add_series", gym())
    monday = world.state.blocks[0].task_id
    world.now = world.at(1, 9)
    world.do("missed", monday)
    assert world.state.tasks[monday].status == "skipped"
    assert world.times("Gym")[0] == "Wed 18:00-19:00"


def test_one_cancelled_repeat_stays_cancelled(world):
    world.do("add_series", gym())
    world.do("cancel", world.state.blocks[0].task_id)
    refresh(world.state, world.now, world.settings)
    assert world.times("Gym")[0] == "Wed 18:00-19:00"


def test_every_repeat_can_change(world):
    world.do("add_series", gym())
    world.do("change_series", 1, Change(start=time(7), days=[1]))
    assert world.times("Gym")[0] == "Tue 07:00-08:00"
    assert len(world.times("Gym")) == 4


def test_every_repeat_can_stop(world):
    world.do("add_series", gym())
    world.do("cancel_series", 1)
    refresh(world.state, world.now, world.settings)
    assert world.times("Gym") == []


def test_a_repeat_works_around_what_is_already_fixed(world):
    world.add("Dinner", fixed_start=world.at(2, 18))
    world.asker.answers = [0]
    world.do("add_series", gym())
    assert "Dinner is already then" in world.asker.said[0]
    assert world.times("Gym")[:2] == ["Mon 18:00-19:00", "Fri 18:00-19:00"]


def test_repeats_keep_coming_as_time_passes(world):
    world.do("add_series", gym())
    world.now = world.at(30)
    refresh(world.state, world.now, world.settings)
    assert max(b.start for b in world.state.blocks) > world.at(50)


def test_a_missed_fixed_event_is_not_moved(world):
    world.add("Class", 60, fixed_start=world.at(0, 10))
    world.now = world.at(0, 12)
    world.asker.answers = ["Leave it"]
    task = next(t for t in world.state.tasks.values() if t.title == "Class")
    world.do("missed", task.id)
    task = world.state.tasks[task.id]
    assert task.status == "skipped"
    assert not world.state.blocks_of(task.id, "planned")


def test_a_missed_fixed_event_can_be_wanted_back(world):
    world.add("Class", 60, fixed_start=world.at(0, 10))
    world.now = world.at(0, 12)
    world.asker.answers = ["Make it pre-emptive"]
    task = next(t for t in world.state.tasks.values() if t.title == "Class")
    world.do("missed", task.id)
    assert world.state.tasks[task.id].fixed_start is None
    assert world.state.blocks_of(task.id, "planned")
