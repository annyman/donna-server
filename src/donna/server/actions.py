"""Everything a client can do, by sentence or by button. Both end in the same calendar rules."""

from __future__ import annotations

import logging
from contextlib import nullcontext
from datetime import date, datetime

from ..agenda import without_slot
from ..app import Donna
from ..calendar import Change, Outcome, Problem
from ..config import Settings
from ..decide import ClefError, TooLong
from ..extract import CloudError, Unreadable
from ..model import State, Task
from . import wire
from .wire import BadRequest

log = logging.getLogger(__name__)


class NeedAnswer(Exception):
    """Donna has a question. The change starts again once it is answered."""

    def __init__(self, question: str, options: list[str] | None):
        super().__init__(question)
        self.question, self.options = question, options


class Answers:
    """Gives the answers so far, in order, and stops at the first question without one."""

    def __init__(self, given: list[tuple[str, object]]):
        self.given = given
        self.position = 0
        self.said = []

    def say(self, text: str) -> None:
        self.said.append(text)

    def _next(self, question: str, options: list[str] | None):
        if self.position < len(self.given) and self.given[self.position][0] == question:
            self.position += 1
            return self.given[self.position - 1][1]
        # The calendar may have changed since, so later answers may not fit any more.
        del self.given[self.position :]
        raise NeedAnswer(question, options)

    def ask(self, question: str) -> str | None:
        return self._next(question, None)

    def choose(self, question: str, options: list[str]) -> int | None:
        return self._next(question, options)


class Collected:
    """A screen that keeps what would be printed, for sending."""

    def __init__(self):
        self.messages = []
        self.days = []
        self.rounds = None  # how long one is, once there are days to show
        self.no_slot = []
        self.about = []  # ids of the tasks the change was about
        self.understood = None
        self.others_moved = False

    def say(self, text: str, detail: bool = False) -> None:
        self.messages.append({"text": text, "detail": detail})

    def thinking(self):
        return nullcontext()

    def can_undo(self) -> None:
        self.others_moved = True

    def changed(self, ids: list[int]) -> None:
        self.about = ids

    def show_day(self, state: State, day: date, now: datetime, settings: Settings) -> None:
        self.days.append(wire.day_view(state, day, now, settings))
        self.rounds = wire.rounds_view(settings)

    def show_days(self, state: State, first: date, count: int, now: datetime, settings: Settings):
        view = wire.plan_view(state, first, count, now, settings)
        self.days += view["days"]
        self.rounds = view["rounds"]
        self.no_slot = [wire.task_view(state, t) for t in without_slot(state, first, count)]


class Actions(Donna):
    """Donna, with buttons."""

    hold = False  # show what a sentence was understood as, instead of adding it

    def act(self, body: dict, typed_at: datetime) -> bool:
        """Do one thing. False if it couldn't be done, with the reason among the messages."""
        name = body.get("action")
        method = getattr(self, f"_do_{name}", None) if isinstance(name, str) else None
        if method is None:
            raise BadRequest(f"unknown action: {name!r}")
        try:
            return method(body, typed_at) is not False
        except (Problem, Unreadable, TooLong, CloudError, ClefError) as problem:
            log.debug("couldn't %s", name, exc_info=True)
            self.screen.say(str(problem))
            return False

    # In words

    def _do_say(self, body: dict, typed_at: datetime) -> bool:
        return self.run(_text(body, "sentence"), typed_at)

    def _do_read(self, body: dict, typed_at: datetime) -> bool:
        """Like `say`, but new tasks are only shown, for the user to correct and add."""
        self.hold = True
        return self._do_say(body, typed_at)

    def _do_waiting(self, body: dict, typed_at: datetime) -> bool:
        """Try a sentence again that was saved when a model couldn't be reached."""
        saved = {item[0]: item for item in self.store.inbox()}
        if _number(body, "id") not in saved:
            raise Problem("That sentence isn't waiting any more.")
        item_id, typed_at, sentence = saved[body["id"]]
        ok, still_waiting = self._attempt(sentence, typed_at)
        if not still_waiting:
            for other, at, text in saved.values():  # the same thing twice in a day is one request
                if (at.date(), text.casefold()) == (typed_at.date(), sentence.casefold()):
                    self.store.remove_from_inbox(other)
        return ok

    def _do_forget(self, body: dict, typed_at: datetime) -> None:
        self.store.remove_from_inbox(_number(body, "id"))

    def _add(self, sentence: str, typed_at: datetime) -> None:
        if not self.hold:
            super()._add(sentence, typed_at)
            return
        items, traits = self._understand(sentence, typed_at)
        pairs = zip(items, traits, strict=True)
        self.screen.understood = [wire.form_of(i, t, self._is_sure) for i, t in pairs]

    # By form

    def _do_add(self, body: dict, typed_at: datetime) -> None:
        forms = body.get("tasks")
        if not isinstance(forms, list) or not forms:
            raise BadRequest("tasks should be a list of tasks")
        read = [wire.read_task(form) for form in forms]
        self._guessed = {id(item): guesses for item, _, guesses in read}
        label = body.get("sentence") or "Add " + ", ".join(item.title for item, _, _ in read)
        items, traits = [item for item, _, _ in read], [traits for _, traits, _ in read]
        self._add_items(items, traits, str(label), typed_at)

    def _build(self, item, traits, typed_at):
        new = super()._build(item, traits, typed_at)
        if new is not None and (guesses := getattr(self, "_guessed", {}).get(id(item))):
            new.guesses = guesses
        return new

    def _do_edit(self, body: dict, typed_at: datetime) -> bool:
        """Give a task new values. What isn't sent stays, and null takes a value away."""
        calendar = self._calendar()
        task = self._task(calendar.state, body)
        given = body.get("set")
        if not isinstance(given, dict) or not given:
            raise BadRequest("set should hold the new values")
        current = wire.task_form(calendar.state, task)
        form = {**current, **given}
        item, traits, _ = wire.read_task(form)
        # Said by the user now, so no longer a guess.
        form["guesses"] = [
            n for n in current["guesses"] if form[n] == current[n] and n not in given
        ]
        every = bool(body.get("every")) and task.series_id is not None
        retimed = any(form[name] != current[name] for name in wire.TIMING)
        if task.series_id and not every:
            item.repeat_days = item.repeat_until = None
        same_deadline = all(form[n] == current[n] for n in ("deadline_date", "deadline_time"))
        if same_deadline:  # it may have passed, which is no reason to refuse other changes
            item.deadline_date = item.deadline_time = None
        if every and not item.repeat_days:
            raise Problem(f"To stop repeating {task.title}, cancel every one of them.")
        if every:
            item.date = None
        if not retimed:  # these are left alone, so times that have passed don't matter
            item = self._without_times(item)
        new = self._build(item, traits, typed_at)
        if new is None:
            return False
        new.guesses = wire.read_task(form)[2]
        label = f"Edit {task.title}"
        if every:
            if not retimed:
                series = calendar.state.series[task.series_id]
                new.start, new.after, new.before = series.start, series.after, series.before
            return self._finish("Changed every", calendar.edit_series(task.series_id, new), label)
        if item.repeat_days:  # one task becomes a routine
            calendar.cancel(task.id)
            return self._finish("Added repeating", calendar.add_series(new), label)
        if same_deadline:
            new.deadline = task.deadline
        return self._finish("Changed", calendar.edit(task.id, new, retimed), label)

    @staticmethod
    def _without_times(item):
        if item.repeat_days is None and item.start_time and item.duration_minutes:
            item.start_time = item.date = item.after_time = item.before_time = None
        elif item.repeat_days is None:
            item.after_time = item.before_time = None
            if item.duration_minutes:
                item.date = None
        return item

    # By button

    def _task(self, state: State, body: dict) -> Task:
        task = state.tasks.get(_number(body, "id"))
        if task is None or task.kind == "break":
            raise Problem("That task isn't on the calendar any more.")
        return task

    def _on(self, body: dict, verb: str, label: str, do) -> bool:
        """Do something to one task."""
        calendar = self._calendar()
        task = self._task(calendar.state, body)
        title = task.title
        outcome = do(calendar, task)
        return self._finish(verb, outcome, f"{label} {title}")

    def _do_move(self, body: dict, typed_at: datetime) -> bool:
        """Drag a task to another time. A fixed one stays fixed, and the rest stay movable."""
        to = wire.checked(body, "to", wire.read_moment, "a time such as 2026-12-31T13:30")
        if to is None:
            raise BadRequest("to should be a time such as 2026-12-31T13:30")

        def move(calendar, task: Task) -> Outcome | None:
            movable = None if task.fixed_start else True
            return calendar.change(task.id, Change(day=to.date(), start=to.time(), movable=movable))

        return self._on(body, "Moved", "Move", move)

    def _do_pin(self, body: dict, typed_at: datetime) -> bool:
        return self._on(body, "Fixed", "Fix", lambda c, task: c.pin(task.id))

    def _do_unpin(self, body: dict, typed_at: datetime) -> bool:
        def free(calendar, task: Task) -> Outcome | None:
            if not task.fixed_start:
                raise Problem(f"{task.title} can already move.")
            return calendar.change(task.id, Change(movable=True))

        return self._on(body, "Made pre-emptive:", "Make movable", free)

    def _do_cancel(self, body: dict, typed_at: datetime) -> bool:
        if not body.get("every"):
            return self._on(body, "Cancelled", "Cancel", lambda c, task: c.cancel(task.id))
        calendar = self._calendar()
        task = self._task(calendar.state, body)
        if not task.series_id:
            raise Problem(f"{task.title} doesn't repeat.")
        outcome = calendar.cancel_series(task.series_id)
        self.screen.say(f"Stopped every {task.title} from now on.")
        return self._finish("", outcome, f"Stop every {task.title}")

    def _do_done(self, body: dict, typed_at: datetime) -> bool:
        return self._on(body, "Finished", "Finish", lambda c, task: c.done(task.id))

    def _do_missed(self, body: dict, typed_at: datetime) -> bool:
        left = wire.checked(body, "minutes_left", wire.whole(0, 6000), "a number of minutes")
        calendar = self._calendar()
        task = self._task(calendar.state, body)
        return self._finish_missed(calendar.missed(task.id, remaining=left), f"Missed {task.title}")

    def _do_more(self, body: dict, typed_at: datetime) -> bool:
        change = Change(extra=_number(body, "minutes", 1, 600))
        return self._on(body, "Extended", "More time for", lambda c, t: c.change(t.id, change))

    def _do_break(self, body: dict, typed_at: datetime) -> bool:
        minutes = wire.checked(body, "minutes", wire.whole(1, 600), "a number of minutes")
        title = str(body.get("title") or "Break")[:60]
        outcome = self._calendar().pause(title, minutes)
        outcome.task = None
        self.screen.say(f"{title} started. The rest moves back.")
        return self._finish("", outcome, title)

    def _do_back(self, body: dict, typed_at: datetime) -> bool:
        outcome = self._calendar().back()
        self.screen.say("Welcome back. The rest starts from now.")
        return self._finish("", outcome, "Back from a break")

    def _do_undo(self, body: dict, typed_at: datetime) -> None:
        self._undo()


def _text(body: dict, name: str) -> str:
    value = body.get(name)
    if not isinstance(value, str) or not value.strip() or len(value) > 2000:
        raise BadRequest(f"{name} should be some text")
    return value.strip()


def _number(body: dict, name: str, low: int = 0, high: int = 2**53) -> int:
    value = wire.checked(body, name, wire.whole(low, high), "a whole number")
    if value is None:
        raise BadRequest(f"{name} is missing")
    return value
