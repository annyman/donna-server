from datetime import datetime, timedelta

import pytest

from donna.calendar import Calendar, refresh
from donna.config import Settings
from donna.model import State, Task

MONDAY = datetime(2026, 12, 28, 9, 0)


class FakeAsker:
    """Answers questions from a script and remembers what was asked."""

    def __init__(self, answers=()):
        self.answers = list(answers)
        self.asked = []
        self.said = []

    def _next(self):
        return self.answers.pop(0) if self.answers else None

    def ask(self, question):
        self.asked.append((question, None))
        return self._next()

    def choose(self, question, options):
        self.asked.append((question, options))
        answer = self._next()
        if isinstance(answer, str):
            return next(i for i, option in enumerate(options) if answer in option)
        return answer

    def say(self, text):
        self.said.append(text)


class World:
    """A calendar with a clock, for driving through several changes."""

    def __init__(self):
        self.now = MONDAY
        self.settings = Settings()
        self.state = State()
        self.asker = FakeAsker()
        self.outcome = None

    def calendar(self):
        refresh(self.state, self.now, self.settings)
        return Calendar(self.state, self.now, self.settings, self.asker)

    def do(self, action, *args, **kwargs):
        self.outcome = getattr(self.calendar(), action)(*args, **kwargs)
        if self.outcome:
            self.state = self.outcome.state
        return self.outcome

    def add(self, title, minutes=60, urgent=False, **values):
        outcome = self.do("add", Task(0, title, duration=minutes, **values), urgent=urgent)
        return outcome and outcome.task

    def at(self, day=0, hour=9, minute=0):
        midnight = MONDAY.replace(hour=0)
        return midnight + timedelta(days=day, hours=hour, minutes=minute)

    def times(self, title):
        ids = [t.id for t in self.state.tasks.values() if t.title == title]
        blocks = [b for b in self.state.blocks if b.task_id in ids and b.state != "missed"]
        return [f"{b.start:%a %H:%M}-{b.end:%H:%M}" for b in sorted(blocks, key=lambda b: b.start)]

    def moved(self):
        return sorted(m.task.title for m in self.outcome.moved)


@pytest.fixture
def world():
    return World()
