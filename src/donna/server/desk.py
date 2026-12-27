"""Runs what clients ask for, and remembers changes that wait for an answer."""

from __future__ import annotations

import contextlib
import copy
import logging
import secrets
import threading
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx

from ..calendar import with_later_repeats
from ..config import ConfigError, Credentials, Settings, database_path
from ..config import load_credentials as read_credentials
from ..config import load_settings as read_settings
from ..decide import Clef
from ..extract import CloudError, Extractor, _reason
from ..model import State
from ..store import ConflictError, Store
from . import wire
from .actions import Actions, Answers, Collected, NeedAnswer
from .wire import BadRequest

log = logging.getLogger(__name__)

KEEP_QUESTIONS = timedelta(minutes=30)
MAX_QUESTIONS = 200
TRIES = 4
MAX_DAYS = 42
LATELY = timedelta(days=1)


class Remembering:
    """A model that isn't asked the same thing twice while one change is worked out."""

    def __init__(self, model, known: dict):
        self._model, self._known = model, known

    def __getattr__(self, name: str):
        method = getattr(self._model, name)

        def ask(*args, **kwargs):
            key = (type(self._model).__name__, name, repr(args), repr(kwargs))
            if key not in self._known:
                self._known[key] = method(*args, **kwargs)
            return copy.deepcopy(self._known[key])  # the app fills in what it gets

        return ask


class Scratch:
    """Stands in for the store, so that a change can be tried without being saved."""

    def __init__(self, state: State):
        self.state = state

    def load(self) -> State:
        return copy.deepcopy(self.state)

    def save(self, state: State, label: str | None = None) -> None:
        self.state = copy.deepcopy(state)


class Stopped(Exception):
    """The user gave up on a change before it was saved."""


class Stoppable(Store):
    """A store that writes nothing more once the user has given up."""

    def __init__(self, path, change: Pending):
        super().__init__(path)
        self.change = change

    @contextlib.contextmanager
    def _unless_stopped(self, saves: bool = True):
        with self.change.lock:
            if self.change.stopped:
                raise Stopped
            yield
            self.change.saved = self.change.saved or saves

    def save(self, state: State, label: str | None = None) -> None:
        with self._unless_stopped(saves=bool(label)):  # upkeep isn't the user's change
            super().save(state, label)

    def undo(self) -> str | None:
        with self._unless_stopped():
            return super().undo()

    def add_to_inbox(self, sentence: str, typed_at: datetime) -> None:
        with self._unless_stopped():
            super().add_to_inbox(sentence, typed_at)


class Steps(logging.Handler):
    """Collects what Donna logs while working on one request."""

    def __init__(self):
        super().__init__(logging.DEBUG)
        self.thread = threading.get_ident()
        self.lines = []
        self.setFormatter(logging.Formatter("%(asctime)s %(name)s: %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        if record.thread == self.thread:
            self.lines.append(self.format(record))


class Pending:
    """A change that is being worked out, possibly over several requests."""

    def __init__(self, body: dict, typed_at: datetime):
        self.id = secrets.token_urlsafe(12)
        self.body, self.typed_at = body, typed_at
        self.answers: list[tuple[str, object]] = []
        self.question: NeedAnswer | None = None
        self.known: dict = {}
        self.lock = threading.Lock()
        self.stopped = self.saved = False


class Desk:
    def __init__(
        self,
        path: Path | str | None = None,
        clock: Callable[[], datetime] = datetime.now,
        settings: Callable[[], Settings] = read_settings,
        credentials: Callable[[], Credentials] = read_credentials,
        ollama: httpx.Client | None = None,
        cloud: httpx.Client | None = None,
    ):
        self.path = path or database_path()
        self.clock = clock
        # Read each time, so that an edit to either file takes effect straight away.
        self.settings, self.credentials = settings, credentials
        self.ollama = ollama or httpx.Client(timeout=120, trust_env=False)
        self.cloud = cloud or httpx.Client(timeout=httpx.Timeout(60, connect=5))
        self.pending: dict[str, Pending] = {}
        self.named: dict[str, Pending] = {}  # by the name the client gave, latest last
        self.lock = threading.Lock()

    @property
    def now(self) -> datetime:
        return self.clock().replace(second=0, microsecond=0)

    # Changing

    def do(self, body: dict) -> dict:
        if not isinstance(body, dict):
            raise BadRequest("send an object with an action")
        return self._work_out(Pending(body, self.now))

    def answer(self, body: dict) -> dict:
        """Carry on with a change, now that its question has an answer. Null is no answer."""
        if not isinstance(body, dict):
            raise BadRequest("send an object with an id and an answer")
        with self.lock:
            change = self.pending.pop(str(body.get("id")), None)
        if change is None:
            message = "That question isn't open any more, so nothing was changed. Try it again."
            return self._reply("failed", Collected(), [message])
        value, options = body.get("answer"), change.question.options
        good = value is None or (
            isinstance(value, str)
            if options is None
            else type(value) is int and 0 <= value < len(options)
        )
        if not good:
            with self.lock:
                self.pending[change.id] = change
            wanted = "text" if options is None else f"a number from 0 to {len(options) - 1}"
            raise BadRequest(f"answer should be {wanted}, or null for no answer")
        if isinstance(value, str):
            value = value.strip() or None
        change.answers.append((change.question.question, value))
        return self._work_out(change)

    def stop(self, body: dict) -> dict:
        """Give up on a change that is being worked out, unless it has been saved already."""
        name = body.get("request") if isinstance(body, dict) else None
        if not isinstance(name, str):
            raise BadRequest("send an object with the request to stop")
        with self.lock:
            # It may not have started yet, as each request has its own thread.
            change = self.named.setdefault(name, Pending({}, self.now))
        with change.lock:
            change.stopped = not change.saved
            return {"stopped": change.stopped}

    def _start(self, change: Pending) -> None:
        """Remember the change by the name the client gave it, so that it can be stopped."""
        name = change.body.get("request")
        if not isinstance(name, str):
            return
        with self.lock:
            earlier = self.named.pop(name, None)
            if earlier is not None and earlier is not change:
                change.stopped = earlier.stopped
            self.named[name] = change
            while len(self.named) > MAX_QUESTIONS:
                del self.named[next(iter(self.named))]

    def _work_out(self, change: Pending) -> dict:
        self._start(change)
        if change.body.get("dev") is not True:
            return self._try(change)
        steps, logger = Steps(), logging.getLogger("donna")
        logger.addHandler(steps)
        try:
            return {**self._try(change), "log": steps.lines}
        finally:
            logger.removeHandler(steps)

    def _try(self, change: Pending) -> dict:
        try:
            return self._attempt(change)
        except BadRequest:
            raise
        except Exception as error:
            log.exception("couldn't %s", change.body.get("action"))
            message = f"Something went wrong in Donna: {error!r}"
            return self._reply("failed", Collected(), [message])

    def _attempt(self, change: Pending) -> dict:
        for _ in range(TRIES):
            store = Stoppable(self.path, change)
            before = store.revision()
            screen, asker = Collected(), Answers(change.answers)
            try:
                ok = self._actions(store, screen, asker, change.known).act(
                    change.body, change.typed_at
                )
                changed = store.revision() != before
            except NeedAnswer as question:
                self._hold(change, question)
                return self._reply("question", screen, asker.said, change)
            except ConflictError:
                log.debug("the calendar changed meanwhile, so trying again")
                continue
            except Stopped:
                return self._reply("failed", Collected(), ["Stopped. Nothing was changed."])
            except ConfigError as error:
                return self._reply("failed", screen, [str(error)])
            finally:
                store.db.close()
            reply = self._reply("done" if ok else "failed", screen, asker.said)
            reply["changed"] = changed
            return reply
        return self._reply("failed", Collected(), ["The calendar is busy. Try that again."])

    def _actions(self, store, screen: Collected, asker: Answers, known: dict) -> Actions:
        credentials = self.credentials()
        return Actions(
            store,
            self.settings(),
            Remembering(Clef(credentials, self.ollama), known),
            Remembering(Extractor(credentials, self.cloud), known),
            screen,
            asker,
            self.clock,
        )

    def _hold(self, change: Pending, question: NeedAnswer) -> None:
        change.question = question
        with self.lock:
            fresh = [p for p in self.pending.values() if self.now - p.typed_at < KEEP_QUESTIONS][
                -MAX_QUESTIONS:
            ]
            self.pending = {p.id: p for p in [*fresh, change]}

    def _reply(
        self, status: str, screen: Collected, said=(), change: Pending | None = None
    ) -> dict:
        reply = {
            "status": status,  # done | question | failed
            "changed": False,
            "now": wire.moment(self.now),
            "messages": [*_lines(said), *screen.messages],
            "others_moved": screen.others_moved,
            "tasks": screen.about,
            "days": screen.days,
            "rounds": screen.rounds,
            "no_slot": screen.no_slot,
            "understood": screen.understood,
            "question": None,
        }
        if change:
            asked = change.question
            reply["question"] = {"id": change.id, "text": asked.question, "options": asked.options}
        return reply

    # Looking

    def plan(self, first: date | None = None, count: int = 1) -> dict:
        now, settings = self.now, self.settings()
        first = first or now.date()
        if not 1 <= count <= MAX_DAYS:
            raise BadRequest(f"days should be from 1 to {MAX_DAYS}")
        for _ in range(TRIES):
            store = Store(self.path)
            screen = Collected()
            try:
                state = self._actions(store, screen, Answers([]), {})._load()
                last = first + timedelta(days=count - 1)
                state = with_later_repeats(state, first, last, now, settings)
                return {
                    **wire.plan_view(state, first, count, now, settings.on(state)),
                    "messages": screen.messages,
                    "undo": store.last_label(),
                    "waiting": [
                        {"id": item_id, "typed_at": wire.moment(at), "sentence": sentence}
                        for item_id, at, sentence in store.inbox()
                    ],
                    "version": store.changes_seen(),
                }
            except ConflictError:
                continue
            finally:
                store.db.close()
        raise ConflictError("The calendar is busy. Try that again.")

    def current(self) -> dict:
        """The least a widget needs."""
        plan = self.plan()
        return {name: plan[name] for name in ("now", "current", "next", "version")}

    def preview(self, body: dict) -> dict:
        """What the plan would be after a change, without making it.

        Only for forms and buttons: sentences take too long, and undo has nothing to show.
        """
        if not isinstance(body, dict) or not isinstance(body.get("change"), dict):
            raise BadRequest("send an object with a change")
        action = body["change"].get("action")
        if action not in ("add", "edit", "move", "pin", "unpin", "cancel", "more", "done"):
            raise BadRequest(f"can't preview {action!r}")
        now, settings = self.now, self.settings()
        first = wire.checked(body, "from", date.fromisoformat, "a date") or now.date()
        count = wire.checked(body, "days", wire.whole(1, MAX_DAYS), f"from 1 to {MAX_DAYS}") or 1
        store = Store(self.path)
        try:
            scratch = Scratch(store.load())
        finally:
            store.db.close()
        screen, asker = Collected(), Answers([])
        actions = self._actions(scratch, screen, asker, {})
        before = actions._load()
        question = None
        try:
            ok = actions.act(body["change"], now)
        except NeedAnswer as asked:
            ok, question = True, {"id": None, "text": asked.question, "options": asked.options}
        after = scratch.load()
        landed = [
            wire.block_view(after, block, now)
            for task_id in screen.about
            for block in after.blocks_of(task_id, "planned")
        ]
        view = with_later_repeats(after, first, first + timedelta(days=count - 1), now, settings)
        return {
            **wire.plan_view(view, first, count, now, settings.on(view)),
            "status": "question" if question else "done" if ok else "failed",
            "messages": [*_lines(asker.said), *screen.messages],
            "question": question,
            "tasks": screen.about,
            "landed": landed,
            "moved": _moved(before, after, screen.about),
        }

    def tasks(self) -> dict:
        """Every task that is still to be done or was on lately, soonest first."""
        now = self.now
        self.plan()  # brings the calendar up to date
        store = Store(self.path)
        try:
            state = store.load()
        finally:
            store.db.close()
        since = now - LATELY
        found = []
        for task in state.tasks.values():
            blocks = state.blocks_of(task.id)
            open_still = task.status in ("active", "waiting", "parked")
            lately = task.status in ("done", "skipped") and any(b.end > since for b in blocks)
            if task.kind == "break" or not (open_still or lately):
                continue
            times = [
                {"start": wire.moment(b.start), "end": wire.moment(b.end), "state": b.state}
                for b in blocks
            ]
            if task.kind == "reminder":
                start = task.fixed_start
            else:
                start = min((b.start for b in blocks if b.end > now), default=None)
                start = start or max((b.start for b in blocks), default=None)
            view = {**wire.task_view(state, task), "start": wire.moment(start), "times": times}
            found.append((start is None, start or now, task.id, view))
        return {
            "now": wire.moment(now),
            "tasks": [f[-1] for f in sorted(found, key=lambda f: f[:3])],
        }

    def task(self, task_id: int) -> dict | None:
        store = Store(self.path)
        try:
            state = store.load()
        finally:
            store.db.close()
        task = state.tasks.get(task_id)
        return task and wire.task_view(state, task)

    # Hearing

    def hear(self, audio: bytes, kind: str) -> dict:
        """Turn speech into text. The recording isn't kept."""
        credentials = self.credentials()
        if not credentials.llm_key:
            raise CloudError("There's no cloud model key yet. Add DONNA_LLM_API_KEY to .env.")
        try:
            reply = self.cloud.post(
                f"{credentials.llm_url}/audio/transcriptions",
                headers={"Authorization": f"Bearer {credentials.llm_key}"},
                files={"file": (f"speech.{SOUNDS[kind]}", audio, kind)},
                data={"model": credentials.speech_model},
            )
        except httpx.HTTPError as error:
            log.debug("speech request failed: %r", error)
            raise CloudError("I can't reach the speech model.") from None
        log.debug("speech reply %s: %s", reply.status_code, reply.text[:2000])
        if reply.is_error:
            raise CloudError(f"The speech model gave error {reply.status_code}.{_reason(reply)}")
        try:
            return {"text": str(reply.json()["text"]).strip()}
        except (ValueError, KeyError, TypeError):
            raise CloudError("The speech model sent something that isn't text.") from None


SOUNDS = {
    "audio/webm": "webm",
    "audio/mp4": "mp4",
    "audio/mpeg": "mp3",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/m4a": "m4a",
    "audio/x-m4a": "m4a",
}


def _lines(texts) -> list[dict]:
    return [{"text": text, "detail": False} for text in texts]


def _moved(before: State, after: State, about: list[int]) -> list[dict]:
    """Other tasks whose times would change."""
    moved = []
    for task_id, task in before.tasks.items():
        if task_id in about or task_id not in after.tasks:
            continue
        old, new = (
            [
                (wire.moment(b.start), wire.moment(b.end))
                for b in state.blocks_of(task_id, "planned")
            ]
            for state in (before, after)
        )
        if old != new:
            moved.append({"id": task_id, "title": task.title, "before": old, "after": new})
    return moved
