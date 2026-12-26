import pytest

from donna.calendar import Problem


def left(world, title):
    task = next(t for t in world.state.tasks.values() if t.title == title)
    return world.state.remaining(task)


def test_lunch_pauses_the_task_and_moves_the_rest_back(world):
    world.add("Model", 120)
    world.add("Drawing", 60)
    world.now = world.at(0, 10)
    world.do("pause", "Lunch", 40)
    assert world.times("Lunch") == ["Mon 10:00-10:40"]
    assert world.times("Model") == ["Mon 09:00-10:00", "Mon 10:40-12:05"]
    assert left(world, "Model") == 70
    assert world.times("Drawing") == ["Mon 12:20-13:30"]


def test_what_was_interrupted_goes_on_before_more_important_tasks(world):
    world.add("Model", 120)
    world.now = world.at(0, 10)
    world.do("pause", "Lunch", 40)
    world.add("Taxes", 60, priority=3)
    assert world.times("Model")[1] < world.times("Taxes")[0]


def test_an_unsplittable_task_can_be_interrupted_by_the_user(world):
    world.add("Gym", 60, splittable=False)
    world.now = world.at(0, 9, 20)
    world.do("pause", "Call", 10)
    assert world.times("Gym") == ["Mon 09:00-09:20", "Mon 09:30-10:10"]


def test_a_break_does_not_move_events(world):
    world.add("Meeting", 30, fixed_start=world.at(0, 10, 30))
    world.now = world.at(0, 10, 15)
    world.do("pause", "Dinner", 60)
    assert world.times("Meeting") == ["Mon 10:30-11:00"]
    assert world.times("Dinner") == ["Mon 10:15-10:30", "Mon 11:00-11:15"]
    assert "Dinner runs into Meeting at 10:30 AM" in world.outcome.notes[0]


def test_a_break_during_an_event_says_so(world):
    world.add("College", 240, fixed_start=world.at(0, 9))
    world.now = world.at(0, 12)
    world.do("pause", "Lunch", 30)
    assert world.times("College") == ["Mon 09:00-13:00"]
    assert "College is on until 1:00 PM" in world.outcome.notes[0]


def test_work_pushed_past_the_end_of_the_day_overflows(world):
    world.now = world.at(0, 18)
    world.add("Model", 120)
    world.now = world.at(0, 19)
    world.do("pause", "Dinner", 60)
    assert all(b.end <= world.at(0, 21) or b.start >= world.at(1) for b in world.state.blocks)
    assert left(world, "Model") == sum(b.effort for b in world.state.blocks_of(1, "planned"))


def test_an_open_break_holds_everything_until_they_are_back(world):
    world.add("Model", 120)
    world.now = world.at(0, 10)
    world.do("pause", "Break", None)
    world.now = world.at(0, 12)
    world.calendar()
    assert left(world, "Model") == 70  # nothing was assumed done meanwhile
    world.do("back")
    assert world.times("Break") == ["Mon 10:00-12:00"]
    assert world.times("Model")[1] == "Mon 12:00-13:25"


def test_a_forgotten_open_break_ends_with_the_day(world):
    world.add("Model", 120)
    world.now = world.at(0, 10)
    world.do("pause", "Break", None)
    world.now = world.at(1, 11)
    world.calendar()
    assert world.times("Break") == ["Mon 10:00-21:00"]
    assert world.times("Model")[1] == "Tue 11:00-12:25"


def test_back_early(world):
    world.add("Model", 120)
    world.now = world.at(0, 10)
    world.do("pause", "Lunch", 60)
    world.now = world.at(0, 10, 30)
    world.do("back")
    assert world.times("Lunch") == ["Mon 10:00-10:30"]
    assert world.times("Model")[1] == "Mon 10:30-11:55"


def test_back_late_asks_whether_the_work_was_done(world):
    world.add("Model", 120)
    world.now = world.at(0, 10)
    world.do("pause", "Lunch", 30)
    world.now = world.at(0, 11)
    world.asker.answers = [1]
    world.do("back")
    assert world.times("Model")[1] == "Mon 10:30-11:55"
    world.asker.answers = [0]
    world.do("back")
    assert world.times("Lunch") == ["Mon 10:00-11:00"]
    assert world.times("Model")[1] == "Mon 11:00-12:25"


def test_back_without_having_left(world):
    with pytest.raises(Problem, match="didn't know you were away"):
        world.do("back")


def test_lost_time_goes_back_in_the_pool(world):
    world.add("Model", 120)
    world.add("Drawing", 60)
    world.add("Class", 30, fixed_start=world.at(0, 13))
    world.now = world.at(0, 14)
    world.calendar()
    world.do("lose_time", world.at(0, 10))
    assert left(world, "Model") == 70
    assert left(world, "Drawing") == 60
    assert world.times("Class") == ["Mon 13:00-13:30"]
    assert min(b.start for b in world.state.blocks if b.state == "planned") == world.now


def test_what_was_cut_short_is_finished_first(world):
    world.add("Drawing", 60)
    world.add("Model", 120)
    world.now = world.at(0, 12)
    world.calendar()
    world.do("lose_time", world.at(0, 10))
    assert world.times("Drawing")[1] == "Mon 12:00-12:10"


def test_lost_time_keeps_the_one_thing_that_was_done(world):
    world.add("Model", 60)
    drawing = world.add("Drawing", 60)
    world.now = world.at(0, 14)
    world.calendar()
    world.do("lose_time", world.at(0, 0), drawing)
    assert left(world, "Model") == 60 and left(world, "Drawing") == 0


def test_lost_time_never_takes_back_what_was_reported_done(world):
    task = world.add("Model", 60)
    world.now = world.at(0, 10)
    world.do("done", task.id)
    world.now = world.at(0, 12)
    with pytest.raises(Problem, match="No pool tasks were planned"):
        world.do("lose_time", world.at(0, 9))
