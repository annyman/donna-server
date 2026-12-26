import copy
from datetime import timedelta

import pytest

from donna.calendar import Change
from donna.model import HIGH, LOW, MEDIUM
from donna.scheduler import rebuild


def fill(world, day, title="Class", **values):
    """Fix a task over the whole of a day's available hours."""
    return world.add(title, 720, fixed_start=world.at(day), **values)


def day_of(world, title):
    return [time.split()[0] for time in world.times(title)]


# Rounds and breaks


def test_work_is_split_into_rounds_with_short_breaks(world):
    world.add("Read")  # 3 rounds of 20 minutes, and 2 breaks of 5
    assert world.times("Read") == ["Mon 09:00-10:10"]
    assert world.state.blocks[0].effort == 60


def test_unsplittable_and_fixed_tasks_have_no_breaks_inside(world):
    world.add("Gym", splittable=False)
    world.add("Class", fixed_start=world.at(0, 14))
    assert world.times("Gym") == ["Mon 09:00-10:00"]
    assert world.times("Class") == ["Mon 14:00-15:00"]


@pytest.mark.parametrize(
    "work, minutes", [(20, 20), (25, 30), (40, 45), (60, 70), (120, 145), (240, 295)]
)
def test_time_with_rests_and_back(world, work, minutes):
    assert world.settings.with_rests(work) == minutes
    assert world.settings.work_in(minutes) == work


def test_there_is_a_break_between_tasks(world):
    world.add("Read", 20)
    world.add("Write", 20)
    assert world.times("Write") == ["Mon 09:35-09:55"]


def test_demanding_tasks_get_a_longer_break_that_a_light_one_cannot_shorten(world):
    world.add("Physics", 20, demand=HIGH)
    world.add("Maths", 20, demand=HIGH)
    assert world.times("Maths") == ["Mon 09:50-10:10"]


# Parts


def test_a_long_task_is_done_in_parts_of_at_most_two_hours(world):
    world.add("Model", 240)
    assert world.times("Model") == ["Mon 09:00-11:25", "Mon 11:40-14:05"]


def test_the_longest_part_can_be_set_per_task(world):
    world.add("Model", 120, max_chunk=60)
    assert world.times("Model") == ["Mon 09:00-10:10", "Mon 10:25-11:35"]


def test_no_part_is_shorter_than_two_rounds(world):
    world.add("Model", 130)
    assert [b.effort for b in world.state.blocks_of(1)] == [90, 40]


def test_a_short_task_is_never_split(world):
    world.add("Class", fixed_start=world.at(0, 10))
    world.add("Read", 60)
    assert world.times("Read") == ["Mon 11:15-12:25"]


def test_an_unsplittable_task_is_never_split(world):
    world.add("Class", 120, fixed_start=world.at(0, 11))
    world.add("Film", 150, splittable=False)
    assert world.times("Film") == ["Mon 13:15-15:45"]


# The day as a whole


def test_the_example_day(world):
    """College and a meeting are fixed. The rest is arranged around them, and overflows."""
    world.now = world.at(0, 8)
    world.add("College", 240, fixed_start=world.at(0, 9))
    world.add("Meeting", 30, fixed_start=world.at(0, 20, 30))
    after_one = world.at(0, 13).time()
    world.add("Model", 240, after=after_one)
    world.add("Gym", 60, after=after_one, splittable=False)
    world.add("Drawing", 60)
    world.add("Project", 120)
    assert world.times("Model") == ["Mon 13:15-15:40", "Mon 17:10-19:35"]
    assert world.times("Gym") == ["Mon 15:55-16:55"]
    assert day_of(world, "Drawing") == ["Tue"]
    assert day_of(world, "Project") == ["Tue"]


def test_equal_tasks_take_turns(world):
    world.add("Model", 240)
    world.add("Drawing", 60)
    world.add("Project", 60)
    order = [world.state.tasks[b.task_id].title for b in world.state.blocks]
    assert sorted(order) == ["Drawing", "Model", "Model", "Project"]
    assert world.times("Model")[1] > max(world.times("Drawing") + world.times("Project"))


def test_turns_already_taken_today_count(world):
    world.add("Model", 240)
    world.add("Drawing", 60)
    world.now = world.at(0, 11, 30)  # Model has had its first turn
    world.add("Project", 60)
    assert max(world.times("Drawing") + world.times("Project")) < world.times("Model")[1]


def test_pool_tasks_stay_inside_available_hours(world):
    world.now = world.at(0, 20, 30)
    world.add("Read")
    assert world.times("Read") == ["Tue 09:00-10:10"]


def test_fixed_events_may_sit_outside_available_hours(world):
    world.add("Party", 120, fixed_start=world.at(0, 23))
    assert world.times("Party") == ["Mon 23:00-01:00"]


def test_an_event_pushes_pool_tasks_aside(world):
    world.now = world.at(0, 8)
    world.add("Read")
    world.add("Dentist", fixed_start=world.at(0, 9, 30))
    assert world.times("Dentist") == ["Mon 09:30-10:30"]
    assert world.times("Read") == ["Mon 10:45-11:55"]


def test_what_starts_soon_stays_where_it_is(world):
    world.now = world.at(0, 8, 45)
    world.add("Read", 60)
    world.add("Tidy", 60)
    world.add("Taxes", 60, priority=HIGH)
    assert world.times("Read") == ["Mon 09:00-10:10"]
    assert world.times("Taxes") == ["Mon 10:25-11:35"]
    assert world.times("Tidy") == ["Mon 11:50-13:00"]


def test_laying_out_the_pool_again_changes_nothing(world):
    for n in range(12):
        world.add(f"T{n}", 30 + 25 * n, priority=1 + n % 3, demand=1 + n % 2)
    rebuild(world.state, world.now, world.settings)
    before = sorted((b.start, b.end, b.task_id) for b in world.state.blocks)
    for _ in range(20):
        rebuild(world.state, world.now, world.settings)
    assert sorted((b.start, b.end, b.task_id) for b in world.state.blocks) == before


# Order and overflow


def test_a_deadline_comes_before_priority(world):
    world.now = world.at(0, 6)
    world.add("Portfolio", 400, priority=HIGH)
    world.add("Rent", 400, priority=LOW, deadline=world.at(0, 21))
    assert set(day_of(world, "Rent")) == {"Mon"}
    assert "Tue" in day_of(world, "Portfolio")


def test_priority_wins_the_earlier_slot(world):
    world.now = world.at(0, 6)
    world.add("Tidy", 400, priority=LOW)
    world.add("Portfolio", 400, priority=HIGH)
    assert world.times("Portfolio")[0] == "Mon 09:00-11:25"
    assert "Tue" in day_of(world, "Tidy")


def test_the_last_of_equal_tasks_overflows(world):
    world.now = world.at(0, 6)
    for title in ("One", "Two", "Three"):
        world.add(title, 240)
    assert set(day_of(world, "One") + day_of(world, "Two")) == {"Mon"}
    assert day_of(world, "Three")[-1] == "Tue"


def test_part_of_a_task_can_overflow(world):
    world.now = world.at(0, 16)
    world.add("Model", 300)
    assert set(day_of(world, "Model")) == {"Mon", "Tue"}
    assert world.state.unplanned(world.state.tasks[1]) == 0


def test_after_one_overflows_to_after_one_tomorrow(world):
    fill(world, 0)
    world.add("Gym", after=world.at(0, 13).time())
    assert world.times("Gym") == ["Tue 13:00-14:10"]


def test_a_task_pushed_back_for_days_gets_its_turn(world):
    """Without this, new medium tasks would keep a low one waiting for ever."""
    world.add("Sort photos", 60, priority=LOW)
    task = world.state.tasks[1]
    for day in range(6):
        world.now = world.at(day, 6)
        for part in range(3):
            world.add(f"Work {day}.{part}", 240, deadline=None, priority=MEDIUM)
        world.now = world.at(day, 23)
        world.calendar()
        if task.id and world.state.tasks[1].status == "done":
            break
    assert world.state.tasks[1].status == "done"
    assert day >= 1  # it did have to wait


# Clashes


def test_a_named_day_without_room_asks(world):
    fill(world, 0)
    today = {"not_before": world.at(0, 0), "not_after": world.at(1, 0)}
    assert world.add("Gym", **today) is None
    question, options = world.asker.asked[0]
    assert question == "There isn't room for Gym on Mon 28 Dec."
    assert options[-1] == "Don't add it"
    world.asker.answers = ["later"]
    world.add("Gym", **today)
    assert day_of(world, "Gym") == ["Tue"]
    world.add("Read")
    assert len(world.asker.asked) == 2  # it isn't asked about again


def test_a_deadline_without_room_suggests_leaving_out_the_least_important(world):
    world.now = world.at(0, 6)
    world.add("Tidy", 400, priority=LOW, deadline=world.at(0, 21))
    world.asker.answers = [0]
    world.add("Essay", 300, priority=HIGH, deadline=world.at(0, 21))
    _, options = world.asker.asked[0]
    assert options[0] == "Leave Tidy unscheduled"
    assert set(day_of(world, "Essay")) == {"Mon"}
    assert world.times("Tidy") == []


def test_no_answer_leaves_everything_alone(world):
    fill(world, 0)
    before = copy.deepcopy(world.state)
    assert world.add("Essay", 60, deadline=world.at(0, 21)) is None
    assert world.state == before


def test_a_bumped_event_moves_later_the_same_day(world):
    world.add("Playing pool", fixed_start=world.at(0, 13), splittable=False)
    world.add("Read", 240)
    world.asker.answers = ["Keep Meeting fixed"]
    world.add("Meeting", 30, fixed_start=world.at(0, 13, 30))
    assert world.times("Playing pool") == ["Mon 14:15-15:15"]


def test_a_bumped_event_moves_earlier_that_day_if_later_is_full(world):
    world.add("Work", 400, fixed_start=world.at(1, 14, 20))
    world.add("Playing pool", fixed_start=world.at(1, 13), splittable=False)
    world.asker.answers = ["Keep Meeting fixed"]
    world.add("Meeting", 30, fixed_start=world.at(1, 13, 30))
    assert world.times("Playing pool") == ["Tue 09:00-10:00"]


def test_a_new_event_can_be_the_one_that_gives_way(world):
    world.add("Gym", 60, fixed_start=world.at(0, 13))
    world.asker.answers = ["Keep Gym fixed"]
    world.add("Modelling", 240, fixed_start=world.at(0, 11))
    assert world.times("Gym") == ["Mon 13:00-14:00"]
    assert world.times("Modelling")[0].startswith("Mon 11:00")
    assert len(world.times("Modelling")) > 1


def test_two_events_never_overlap(world):
    world.add("Dentist", fixed_start=world.at(0, 15))
    assert world.add("Haircut", fixed_start=world.at(0, 15, 30)) is None


# Urgent


def test_an_urgent_task_cuts_in_and_the_other_goes_on_after(world):
    world.add("Read", 120)
    world.now = world.at(0, 10)
    world.add("Call", 30, urgent=True, splittable=False)
    assert world.times("Call") == ["Mon 10:15-10:45"]
    assert world.times("Read") == ["Mon 09:00-10:00", "Mon 11:00-12:25"]
    assert world.state.remaining(world.state.tasks[1]) == 70  # 50 minutes were done


def test_an_urgent_task_waits_for_an_unsplittable_one(world):
    world.add("Exam prep", 120, splittable=False)
    world.now = world.at(0, 10)
    world.add("Call", 30, urgent=True, splittable=False)
    assert world.times("Call") == ["Mon 11:15-11:45"]


# Running over


def test_needing_longer_moves_the_rest_back(world):
    world.add("Read", 60)
    world.add("Write", 60)
    world.now = world.at(0, 9, 30)
    world.do("change", 1, Change(extra=20))
    assert world.times("Read") == ["Mon 09:00-10:35"]
    assert world.times("Write") == ["Mon 10:50-12:00"]


def test_needing_longer_just_after_the_end_goes_on_next(world):
    world.add("Read", 60)
    world.add("Write", 120)
    world.now = world.at(0, 10, 12)
    world.do("change", 1, Change(extra=20))
    assert world.times("Read") == ["Mon 09:00-10:10", "Mon 10:25-10:45"]
    assert world.times("Write") == ["Mon 11:00-13:25"]


def test_finishing_early_moves_the_rest_up(world):
    world.add("Read", 120)
    world.add("Write", 60)
    world.now = world.at(0, 9, 30)
    world.do("done", 1)
    assert world.times("Read") == ["Mon 09:00-09:30"]
    assert world.times("Write") == ["Mon 09:45-10:55"]


def test_working_late_and_stopping_early(world):
    world.now = world.at(0, 20)
    world.add("Model", 120)
    assert "Tue" in day_of(world, "Model")
    world.do("work_until", world.at(0, 23))
    assert world.times("Model") == ["Mon 20:00-22:25"]
    world.now += timedelta(minutes=1)
    world.do("work_until", world.at(0, 24))
    assert world.times("Model") == ["Mon 20:00-22:25"]
