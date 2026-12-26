import pytest

from donna.calendar import refresh
from donna.model import Block, Series, State, Task
from donna.store import UNDO_DEPTH, ConflictError, Store


@pytest.fixture
def path(tmp_path):
    return tmp_path / "nested" / "donna.db"


def test_everything_survives_a_restart(path, world):
    from datetime import date, time

    world.add("Read", guesses=["demand"], deadline=world.at(2), splittable=False)
    world.do("add_series", Series(0, "Gym", [0], date(2026, 12, 28), start=time(18), duration=60))
    store = Store(path)
    store.load()
    store.save(world.state)
    assert Store(path).load() == world.state


def test_undo_steps_back_one_change_at_a_time(path):
    store = Store(path)
    store.load()
    store.save(State({1: Task(1, "One")}), "add one")
    store.save(State({1: Task(1, "One"), 2: Task(2, "Two")}), "add two")
    assert store.undo() == "add two"
    assert list(store.load().tasks) == [1]
    assert store.undo() == "add one"
    assert store.load() == State()
    assert store.undo() is None


def test_upkeep_is_not_undoable(path, world):
    store = Store(path)
    state = store.load()
    state.tasks[1] = Task(1, "Read", duration=60)
    state.blocks.append(Block(1, world.at(0, 9), world.at(0, 10)))
    store.save(state, "add read")
    refresh(state, world.at(0, 12), world.settings)
    store.save(state)
    assert store.undo() == "add read"


def test_history_is_limited(path):
    store = Store(path)
    store.load()
    for n in range(UNDO_DEPTH + 10):
        store.save(State(), f"change {n}")
    undone = 0
    while store.undo():
        undone += 1
    assert undone == UNDO_DEPTH


def test_two_commands_cannot_overwrite_each_other(path):
    first, second = Store(path), Store(path)
    first.load()
    second.load()
    first.save(State({1: Task(1, "One")}), "one")
    with pytest.raises(ConflictError):
        second.save(State({1: Task(1, "Two")}), "two")
    assert Store(path).load().tasks[1].title == "One"


def test_a_failed_save_changes_nothing(path):
    store = Store(path)
    store.load()
    store.save(State({1: Task(1, "One")}))
    with pytest.raises(Exception, match="type"):
        store.save(State({1: Task(1, object())}), "bad")
    assert store.load().tasks[1].title == "One"
    assert store.undo() is None


def test_the_inbox_keeps_order_and_time(path, world):
    store = Store(path)
    store.add_to_inbox("one", world.at(0))
    store.add_to_inbox("two", world.at(1))
    items = Store(path).inbox()
    assert [(at, text) for _, at, text in items] == [(world.at(0), "one"), (world.at(1), "two")]
    store.remove_from_inbox(items[0][0])
    assert len(store.inbox()) == 1
