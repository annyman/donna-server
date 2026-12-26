import io
from datetime import time

import pytest
from rich.console import Console

from donna.model import HIGH, LOW, Task
from donna.views import show_day, show_days


@pytest.fixture
def lines(world):
    def draw(width=110, show=show_day, *extra):
        out = io.StringIO()
        console = Console(file=out, width=width, highlight=False)
        show(console, world.state, world.now.date(), *extra, world.now, world.settings)
        return out.getvalue().splitlines()

    return draw


def cells(line):
    return [cell.strip() for cell in line.strip("│").split("│")]


def test_each_task_has_a_row_with_its_own_priority_and_load(world, lines):
    world.add("Physics", 120, priority=HIGH, demand=HIGH, guesses=["demand"])
    world.add("Tidy", 30, priority=LOW, demand=LOW)
    table = lines()
    row = next(cells(line) for line in table if "Physics" in line)
    assert row[1:] == ["9:00 AM - 11:25 AM", "2h 25", "6 x 20 min", "Physics", "High", "High ?"]
    row = next(cells(line) for line in table if "Tidy" in line)
    assert row[1:] == ["11:40 AM - 12:15 PM", "35 min", "1 x 20 + 10 min", "Tidy", "Low", "Low"]


def timeline(output):
    """The lines below the table."""
    return output[next(i for i, line in enumerate(output) if line.startswith("╰")) + 2 :]


def test_the_timeline_follows_the_table(world, lines):
    world.add("Physics", 120)
    world.add("Dentist", 60, fixed_start=world.at(0, 15))
    now, top, middle, _, ticks, axis, labels, *_ = timeline(lines())
    assert "now" in now
    assert "Physics" in middle and "Dentist" in middle and "free" in middle
    assert axis.endswith("▶")
    assert [word for word in labels.split()] == ["9am", "11:25am", "3pm", "4pm", "9pm"]
    first, second = (len(part) for part in top.split())
    assert first == pytest.approx(second * 145 / 60, abs=2)  # to scale
    assert ticks.index("│") == top.index("▐")


@pytest.mark.parametrize("width", [60, 80, 100, 137])
def test_blocks_start_and_end_on_their_time_marks(world, lines, width):
    for hour, minutes in ((10, 60), (12, 90), (14, 60), (15, 120), (20, 60)):
        world.add(f"At {hour}", minutes, fixed_start=world.at(0, hour))
    _, top, _, _, ticks, *_ = timeline(lines(width))
    edges = [i for i, character in enumerate(top) if character in "▐▌"]
    assert len(edges) == 9  # the blocks at 14:00 and 15:00 touch, and share a mark
    assert all(ticks[edge] == "│" for edge in edges)


def test_an_empty_morning_is_left_out(world, lines):
    world.add("Exercise", 60, fixed_start=world.at(0, 19))
    world.now = world.at(0, 18, 40)
    now, _, middle, _, _, _, labels, *_ = timeline(lines())
    assert labels.split() == ["6pm", "7pm", "8pm", "9pm"]
    assert "Exercise" in middle
    assert now.index("now") < middle.index("▐")


def test_a_morning_with_tasks_is_kept(world, lines):
    world.add("Run", 60, fixed_start=world.at(0, 9))
    world.now = world.at(0, 18, 40)
    assert timeline(lines())[6].split()[:2] == ["9am", "10am"]


def test_now_is_shown_even_after_hours(world, lines):
    world.add("Run", 60, fixed_start=world.at(0, 19))
    world.now = world.at(0, 22, 30)
    assert "now" in timeline(lines())[0]


@pytest.mark.parametrize("width", [60, 80, 118])
@pytest.mark.parametrize("minutes_in", [0, 1, 40, 57, 60, 90, 119])
def test_the_now_line_is_at_the_right_place(world, lines, width, minutes_in):
    world.add("Exercise", 60, fixed_start=world.at(0, 19))
    world.add("Stretch", 60, fixed_start=world.at(0, 18))
    world.settings.hours[0] = [(time(9), time(20))]
    world.now = world.at(0, 18, minutes_in)
    word, *_, ticks, axis, labels = timeline(lines(width))[:7]
    at = word.index("now") + 1  # the middle of the word
    first, last = axis.index("┝"), axis.rindex("┿")
    assert at == pytest.approx(first + (last - first) * minutes_in / 120, abs=0.5)
    assert ticks[at] == "│" and axis[at] in "┝┿"


def test_a_narrow_block_shows_its_number_instead(world, lines):
    world.add("Physics", 120)
    world.add("Ring the bank", 15)
    middle = timeline(lines(width=80))[2]
    assert "Ring" not in middle and "2" in middle


def test_blocks_are_coloured_like_their_table_row(world):
    world.add("Physics", 120)
    console = Console(file=io.StringIO(), width=110, force_terminal=True, color_system="truecolor")
    show_day(console, world.state, world.now.date(), world.now, world.settings)
    out = console.file.getvalue()
    assert "38;2;143;176;238" in out  # the name in the table
    assert sum("48;2;143;176;238" in line for line in out.splitlines()) == 3  # its block
    assert "░" not in out


def test_the_timeline_copes_with_awkward_days(world, lines):
    world.add("गणित का अभ्यास और 数学 🎓", 45)
    world.add("Party", 180, fixed_start=world.at(0, 22, 30))
    world.add("Early", 5, fixed_start=world.at(0, 9))
    for width in (40, 60, 80, 200):
        for day in (0, 1):
            console = Console(file=io.StringIO(), width=width)
            show_day(console, world.state, world.at(day).date(), world.now, world.settings)
            assert "▶" in console.file.getvalue()


def test_the_deadline_column_appears_only_when_needed(world, lines):
    world.add("Read")
    assert not any("Due" in line for line in lines())
    world.add("Essay", deadline=world.at(1, 21))
    assert any("Tue 29 Dec" in line for line in lines())


def test_a_day_fits_a_normal_terminal(world, lines):
    world.add("A fairly long task name that needs to wrap somewhere", deadline=world.at(1, 21))
    table = lines(width=80)
    assert table[2].endswith("╮")  # nothing was cut off at the edge
    assert all(len(line) <= 80 for line in timeline(table))
    row = next(cells(line) for line in table if "9:00 AM - 10:10 AM" in line)
    assert row[-3:] == ["Medium", "Medium", "Tue 29 Dec 9pm"]


def test_task_names_cannot_break_the_layout(world, lines):
    world.add("Read [bold]chapter[/] 3")
    assert any("Read [bold]chapter[/] 3" in line for line in lines())


def test_tasks_without_a_slot_are_listed(world, lines):
    world.state.tasks[9] = Task(9, "Someday", duration=60, status="parked")
    assert any("Someday (1h)" in line for line in lines(110, show_days, 1))


def test_cancelled_tasks_are_not_shown(world, lines):
    """Calendars saved by earlier versions can hold leftovers of a cancelled task."""
    task = world.add("Exercise")
    world.state.tasks[task.id].status = "cancelled"
    assert not any("Exercise" in line for line in lines())
