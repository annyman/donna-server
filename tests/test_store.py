import json
import sqlite3

import pytest

from donna.calendar import Change, refresh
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


def test_a_calendar_from_before_the_pool_opens_and_can_undo(path):
    """Version 1 had fewer columns, in its tables and in its undo history."""
    task = {
        "id": 1, "title": "Read", "kind": "task", "duration": 60, "priority": 2, "demand": 2,
        "splittable": 1, "fixed_start": None, "deadline": None, "not_before": None,
        "not_after": None, "max_chunk": None, "status": "active", "misses": 0, "use_slack": 0,
        "late_ok": 0, "guesses": "[]", "series_id": None, "occurrence": None,
    }  # fmt: skip
    block = {
        "task_id": 1, "start": "2026-12-28T09:00:00", "end": "2026-12-28T10:00:00",
        "state": "planned", "credit": 0, "interrupted": 0,
    }  # fmt: skip
    path.parent.mkdir()
    db = sqlite3.connect(path)
    for name, row in (("tasks", task), ("blocks", block)):
        db.execute(f"CREATE TABLE {name} ({', '.join(row)})")
        db.execute(f"INSERT INTO {name} VALUES ({', '.join('?' * len(row))})", [*row.values()])
    db.execute(
        "CREATE TABLE history (id INTEGER PRIMARY KEY AUTOINCREMENT, label TEXT, state TEXT)"
    )
    old = json.dumps({"tasks": [task], "series": [], "blocks": [block]})
    db.execute("INSERT INTO history (label, state) VALUES ('before', ?)", (old,))
    db.execute("PRAGMA user_version = 1")
    db.commit()
    db.close()

    store = Store(path)
    state = store.load()
    assert state.tasks[1] == Task(1, "Read", duration=60)
    assert state.blocks[0].effort == 60
    store.save(state, "change")
    assert store.undo() == "change" and store.undo() == "before"
    assert store.load() == state


def test_every_change_is_logged_for_good(world):
    store = Store(":memory:")

    def entries():
        rows = store.db.execute("SELECT action, sentence, changes FROM log ORDER BY id")
        return [(r["action"], r["sentence"], json.loads(r["changes"])) for r in rows]

    store.load()
    task = world.add("Read", 60)
    store.save(world.state, label="read 1h")
    assert entries()[0][:2] == ("change", "read 1h")
    assert entries()[0][2]["tasks"]["added"][0]["title"] == "Read"

    world.do("change", task.id, Change(duration=90))
    store.save(world.state, label="read takes 90 min")
    assert entries()[1][2]["tasks"]["changed"][str(task.id)]["duration"] == [60, 90]
    assert entries()[1][2]["blocks"].keys() == {"added", "removed"}

    store.save(world.state)  # nothing new to say
    assert len(entries()) == 2
    store.undo()
    action, sentence, changes = entries()[2]
    assert (action, sentence) == ("undo", "read takes 90 min")
    assert changes["tasks"]["changed"][str(task.id)]["duration"] == [90, 60]

    for n in range(UNDO_DEPTH + 5):
        store.load()
        world.state.tasks[task.id].duration = 100 + n
        store.save(world.state, label=str(n))
    assert len(entries()) == UNDO_DEPTH + 8


def test_the_log_starts_with_what_was_already_there(world, tmp_path):
    store = Store(tmp_path / "donna.db")
    world.add("Read", 60)
    store.load()
    store.save(world.state, label="read")
    store.db.execute("DROP TABLE log")  # a calendar from before there was one
    store = Store(tmp_path / "donna.db")
    store.load()
    world.add("Gym", 60)
    store.save(world.state, label="gym")
    changes = json.loads(store.db.execute("SELECT changes FROM log").fetchone()[0])
    assert {t["title"] for t in changes["tasks"]["added"]} == {"Read", "Gym"}
