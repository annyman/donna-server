import io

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
    assert row[1:] == ["9:00 AM - 11:00 AM", "2h", "Physics", "High", "High ?"]
    row = next(cells(line) for line in table if "Tidy" in line)
    assert row[1:] == ["11:10 AM - 11:40 AM", "30 min", "Tidy", "Low", "Low"]


def test_longer_blocks_are_taller(world, lines):
    world.add("Long", 180)
    world.add("Short", 30)
    assert sum("█" in line for line in lines()) == 3 + 1


def test_the_deadline_column_appears_only_when_needed(world, lines):
    world.add("Read")
    assert not any("Due" in line for line in lines())
    world.add("Essay", deadline=world.at(1, 21))
    assert any("Tue 29 Dec" in line for line in lines())


def test_a_day_fits_a_normal_terminal(world, lines):
    world.add("A fairly long task name that needs to wrap somewhere", deadline=world.at(1, 21))
    table = lines(width=80)
    assert table[2].endswith("╮")  # nothing was cut off at the edge
    row = next(cells(line) for line in table if "9:00 AM - 10:00 AM" in line)
    assert row[-3:] == ["Medium", "Medium", "Tue 29 Dec"]


def test_task_names_cannot_break_the_layout(world, lines):
    world.add("Read [bold]chapter[/] 3")
    assert any("Read [bold]chapter[/] 3" in line for line in lines())


def test_tasks_without_a_slot_are_listed(world, lines):
    world.state.tasks[9] = Task(9, "Someday", duration=60, status="parked")
    assert any("Someday (1h)" in line for line in lines(110, show_days, 1))
