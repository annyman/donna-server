"""SQLite storage. Each change is saved in one transaction, with a snapshot for undo."""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import MISSING, asdict, fields
from datetime import date, datetime, time
from pathlib import Path

from .model import Block, DayEnd, Series, State, Task

log = logging.getLogger(__name__)

UNDO_DEPTH = 50
SCHEMA_VERSION = 2
_KINDS = {"tasks": Task, "series": Series, "blocks": Block, "ends": DayEnd}
_TYPES = {"datetime": datetime, "date": date, "time": time}


class ConflictError(Exception):
    """Another donna command changed the calendar in the meantime."""


def _columns(cls) -> list[str]:
    return [f.name for f in fields(cls)]


def _encode(value):
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, list):
        return json.dumps(value)
    return value


def _decode(cls, row: dict):
    values = {}
    for f in fields(cls):
        if f.name not in row:
            continue  # saved by an earlier version, so the default applies
        value = row[f.name]
        base = f.type.split(" ")[0]
        if value is None:
            if f.default not in (None, MISSING):
                continue
        elif base in _TYPES:
            value = _TYPES[base].fromisoformat(value)
        elif base.startswith("list") and isinstance(value, str):
            value = json.loads(value)
        elif base == "bool":
            value = bool(value)
        values[f.name] = value
    return cls(**values)


def _rows(state: State) -> dict[str, list[dict]]:
    items = {
        "tasks": state.tasks.values(),
        "series": state.series.values(),
        "blocks": state.blocks,
        "ends": state.ends.values(),
    }
    return {
        name: [{k: _encode(v) for k, v in asdict(item).items()} for item in group]
        for name, group in items.items()
    }


def _state(rows: dict[str, list[dict]]) -> State:
    tasks, series, blocks, ends = (
        [_decode(cls, row) for row in rows.get(name, [])] for name, cls in _KINDS.items()
    )
    return State(
        {t.id: t for t in tasks}, {s.id: s for s in series}, blocks, {e.day: e for e in ends}
    )


class Store:
    def __init__(self, path: Path | str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.version = 0
        self._create()

    def _create(self) -> None:
        found = self.db.execute("PRAGMA user_version").fetchone()[0]
        if found > SCHEMA_VERSION:
            raise ConflictError("This calendar was made by a newer version of Donna.")
        with self._transaction():
            for name, cls in _KINDS.items():
                columns = ", ".join(f'"{c}"' for c in _columns(cls))
                self.db.execute(f"CREATE TABLE IF NOT EXISTS {name} ({columns})")
                there = {row["name"] for row in self.db.execute(f"PRAGMA table_info({name})")}
                for column in _columns(cls):
                    if column not in there:
                        self.db.execute(f'ALTER TABLE {name} ADD COLUMN "{column}"')
            self.db.execute("CREATE TABLE IF NOT EXISTS meta (version INTEGER NOT NULL)")
            self.db.execute("INSERT INTO meta SELECT 0 WHERE NOT EXISTS (SELECT 1 FROM meta)")
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS history"
                " (id INTEGER PRIMARY KEY AUTOINCREMENT, label TEXT, state TEXT)"
            )
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS inbox"
                " (id INTEGER PRIMARY KEY AUTOINCREMENT, typed_at TEXT, sentence TEXT)"
            )
            self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def _transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        return self.db  # commits on success, rolls back on error

    def load(self) -> State:
        with self.db:
            self.db.execute("BEGIN")
            self.version = self.db.execute("SELECT version FROM meta").fetchone()[0]
            return _state(self._read())

    def _read(self) -> dict[str, list[dict]]:
        return {
            name: [dict(r) for r in self.db.execute(f"SELECT * FROM {name} ORDER BY rowid")]
            for name in _KINDS
        }

    def _write(self, rows: dict[str, list[dict]]) -> None:
        for name, cls in _KINDS.items():
            columns = _columns(cls)
            self.db.execute(f"DELETE FROM {name}")
            self.db.executemany(
                f"INSERT INTO {name} ({', '.join(columns)})"
                f" VALUES ({', '.join(':' + c for c in columns)})",
                rows[name],
            )
        self.db.execute("UPDATE meta SET version = version + 1")

    def save(self, state: State, label: str | None = None) -> None:
        """Save the calendar. A label makes the change undoable."""
        with self._transaction():
            current = self.db.execute("SELECT version FROM meta").fetchone()[0]
            if current != self.version:
                raise ConflictError("The calendar changed while I was working. Try that again.")
            if label:
                self.db.execute(
                    "INSERT INTO history (label, state) VALUES (?, ?)",
                    (label, json.dumps(self._read())),
                )
                self.db.execute(
                    "DELETE FROM history WHERE id <= (SELECT MAX(id) FROM history) - ?",
                    (UNDO_DEPTH,),
                )
            self._write(_rows(state))
        self.version += 1
        log.debug(
            "saved %d tasks and %d blocks, undo as %r", len(state.tasks), len(state.blocks), label
        )

    def undo(self) -> str | None:
        """Restore the calendar from before the last change and return that change's label."""
        with self._transaction():
            row = self.db.execute("SELECT * FROM history ORDER BY id DESC LIMIT 1").fetchone()
            if row is None:
                return None
            self._write(_rows(_state(json.loads(row["state"]))))
            self.db.execute("DELETE FROM history WHERE id = ?", (row["id"],))
        return row["label"]

    def inbox(self) -> list[tuple[int, datetime, str]]:
        rows = self.db.execute("SELECT * FROM inbox ORDER BY id")
        return [(r["id"], datetime.fromisoformat(r["typed_at"]), r["sentence"]) for r in rows]

    def add_to_inbox(self, sentence: str, typed_at: datetime) -> None:
        self.db.execute(
            "INSERT INTO inbox (typed_at, sentence) VALUES (?, ?)",
            (typed_at.isoformat(), sentence),
        )

    def remove_from_inbox(self, item_id: int) -> None:
        self.db.execute("DELETE FROM inbox WHERE id = ?", (item_id,))
