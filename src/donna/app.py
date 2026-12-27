"""Turns a sentence into a change to the calendar."""

from __future__ import annotations

import copy
import logging
import re
from datetime import date, datetime, time, timedelta
from difflib import SequenceMatcher
from textwrap import shorten

from rich.markup import escape

from .asides import (
    BACK,
    HOURS,
    LOST,
    PAUSE,
    Aside,
    break_name,
    find_length,
    read_aside,
    read_end,
    read_lost_length,
    read_since,
)
from .calendar import (
    Calendar,
    Change,
    Moved,
    Outcome,
    Problem,
    moves_between,
    recent,
    refresh,
    upcoming,
    with_later_repeats,
)
from .config import Settings
from .decide import ALL_TODAY, MAX_ENTRIES, Clef, ClefError, Guess, TooLong, Traits
from .extract import CloudError, Extractor, Item, Unreadable, parse_duration
from .model import Series, State, Task, day_end, day_start
from .store import Store
from .sweep import Sweep, read_sweep, span_of
from .views import Screen, day_name, show_change, show_moves
from .when import names_today, read_days

log = logging.getLogger(__name__)

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
MAX_DAYS_SHOWN = 31
CLOSE_ENOUGH = 0.75  # how alike a name must be to be taken for a task
# Common requests answered without asking any model, so they work even if Ollama is off.
PLAIN = {
    "": ("view", "today"),
    "today": ("view", "today"),
    "what's today": ("view", "today"),
    "tomorrow": ("view", "tomorrow"),
    "what's tomorrow": ("view", "tomorrow"),
    "week": ("view", "this_week"),
    "this week": ("view", "this_week"),
    "next week": ("view", "next_week"),
    "undo": ("undo", None),
}


class Donna:
    def __init__(
        self,
        store: Store,
        settings: Settings,
        clef: Clef,
        extractor: Extractor,
        screen: Screen,
        asker,
        clock=datetime.now,
    ):
        self.store = store
        self.settings = settings
        self.clef = clef
        self.extractor = extractor
        self.screen = screen
        self.asker = asker
        self.clock = clock

    @property
    def now(self) -> datetime:
        return self.clock().replace(second=0, microsecond=0)

    def run(self, sentence: str, typed_at: datetime | None = None, others: bool = True) -> bool:
        """Handle one sentence, then any that were waiting. False if it couldn't be done."""
        typed_at = typed_at or self.now
        waiting = [item for item in self.store.inbox() if not self._is_repeat(item, sentence)]
        ok, saved = self._attempt(sentence, typed_at)
        if saved:
            self.store.add_to_inbox(sentence, typed_at)
            self.screen.print("I saved your sentence and will come back to it once that works.")
        elif waiting and others:
            self._work_through(waiting)
        return ok

    def _is_repeat(self, item: tuple[int, datetime, str], sentence: str) -> bool:
        """Typing a saved sentence again replaces it, so it isn't added twice."""
        item_id, typed_at, saved = item
        if typed_at.date() != self.now.date() or saved.casefold() != sentence.casefold():
            return False
        self.store.remove_from_inbox(item_id)
        return True

    def _attempt(self, sentence: str, typed_at: datetime) -> tuple[bool, bool]:
        """Returns (it worked, it should be saved for later)."""
        try:
            self._handle(sentence, typed_at)
        except (Problem, Unreadable, TooLong) as problem:
            log.debug("gave up on %r", sentence, exc_info=True)
            self.screen.print(escape(str(problem)))
            return False, False
        except (CloudError, ClefError) as problem:
            log.debug("stopped on %r", sentence, exc_info=True)
            self.screen.print(escape(str(problem)))
            return False, not sentence.rstrip().endswith("?")
        return True, False

    def _work_through(self, waiting: list[tuple[int, datetime, str]]) -> None:
        # The same sentence saved twice on one day is one request.
        latest = {(at.date(), text.casefold()): item_id for item_id, at, text in waiting}
        for item_id, _, _ in waiting:
            if item_id not in latest.values():
                self.store.remove_from_inbox(item_id)
        waiting = [item for item in waiting if item[0] in latest.values()]

        for position, (item_id, typed_at, sentence) in enumerate(waiting):
            self.screen.print(
                f"\nSaved {typed_at:%a %-I:%M %p}: [italic]{escape(sentence)}[/italic]"
            )
            ok, still_waiting = self._attempt(sentence, typed_at)
            if still_waiting:
                left = len(waiting) - position
                self.screen.print(f"{left} saved sentence{'s' * (left > 1)} still waiting.")
                return
            self.store.remove_from_inbox(item_id)
            if not ok:
                self.screen.print("I won't try that one again, so type it afresh if you need it.")

    # Understanding

    def _handle(self, sentence: str, typed_at: datetime) -> None:
        plain = re.sub(r"\s+", " ", sentence.lower().replace("’", "'")).strip(" ?.!")
        if plain in PLAIN:
            intent, view = PLAIN[plain]
            sure = True
        elif aside := read_aside(sentence, self.now, self._closes()):
            log.debug("read without a model: %s", aside)
            self._aside(aside, sentence)
            return
        elif sweep := read_sweep(sentence, self.now):
            log.debug("read without a model: %s", sweep)
            self._clear(sweep, sentence)
            return
        else:
            with self._thinking():
                route = self.clef.route(sentence)
            intent, view = route.intent.value, route.view.value
            sure = self._is_sure(route.intent)
        log.debug("intent %s, view %s, sure %s", intent, view, sure)

        if intent in (PAUSE, BACK, LOST, HOURS):
            if not sure:
                self.screen.print(f"I took that as: {intent}?", style="dim")
            self._aside(self._complete_aside(intent, sentence), sentence)
            return
        if intent == "view":
            self._view(view, sentence, typed_at)
            return
        if intent == "undo":
            self._undo()
            return
        if not sure:
            self.screen.print(f"I took that as: {intent}?", style="dim")
        if intent == "add":
            self._add(sentence, typed_at)
        elif intent == "missed":
            self._missed(sentence, typed_at, partly=route.partly_done.value)
        else:
            whole_series = route.whole_series.value
            {"change": self._change, "cancel": self._cancel, "done": self._done}[intent](
                sentence, typed_at, whole_series
            )

    def _thinking(self):
        return self.screen.thinking()

    def _is_sure(self, guess: Guess) -> bool:
        return guess.confidence >= self.settings.confidence

    def _load(self) -> State:
        """The calendar as of now, with any upkeep saved."""
        state = self.store.load()
        before = copy.deepcopy(state)
        notes = refresh(state, self.now, self.settings)
        if state != before:
            self.store.save(state)
        moved = [m for m in moves_between(before, state) if any(b.end > self.now for b in m.before)]
        # Blocks that simply finished aren't moves.
        moved = [m for m in moved if m.changed_day]
        show_moves(self.screen, moved, self.now)
        for note in notes:
            self.screen.print(f"  {escape(note)}")
        return state

    def _calendar(self) -> Calendar:
        return Calendar(self._load(), self.now, self.settings, self.asker)

    def _finish(self, verb: str, outcome: Outcome | None, sentence: str) -> bool:
        if outcome is None:
            self.screen.print("Nothing was changed.")
            return False
        before = self.store.load()
        self.store.save(outcome.state, label=sentence)
        show_change(self.screen, verb, outcome, self.now)
        self._show_changed(before, outcome.state, outcome.moved, [outcome.task])
        return True

    def _show_changed(
        self, before: State, after: State, moved: list[Moved], subjects: list[Task | None]
    ) -> None:
        """What went to another day, then the new timetable."""
        self.screen.changed([task.id for task in subjects if task])
        show_moves(self.screen, [m for m in moved if m.changed_day], self.now)
        if moved:
            self.screen.undo_hint()
        today = self.now.date()
        days = set()
        for task in subjects:
            blocks = after.blocks_of(task.id, "planned") if task else []
            days |= {b.start.date() for b in blocks[:1]}
        changed = sorted(
            day
            for day in {b.start.date() for b in [*before.blocks, *after.blocks]}
            if day >= today and _plan_of(before, day) != _plan_of(after, day)
        )
        if today in changed or not days:
            days |= set(changed[:1])
        for day in sorted(days):
            self.screen.show_day(after, day, self.now, self.settings.on(after))

    # Viewing and undo

    def _view(self, view: str, sentence: str, typed_at: datetime) -> None:
        today = self.now.date()
        monday = today - timedelta(days=today.weekday())
        first, count = today, 1
        # Dates are read here first, as clef-flash can only choose from the days it is offered.
        asked = read_days(sentence, typed_at.date())
        if view == "other" and not asked:
            with self._thinking():
                asked = self.extractor.days(sentence, typed_at)
            if not asked:
                raise Problem(
                    "I couldn't tell which days you meant."
                    ' Try a date, like "4 jan" or "the week of 4 jan".'
                )
        if asked:
            first, count = asked[0], (asked[1] - asked[0]).days + 1
            if count > MAX_DAYS_SHOWN:
                self.screen.print(f"That's {count} days, so here are the first {MAX_DAYS_SHOWN}.")
                count = MAX_DAYS_SHOWN
        elif view == "tomorrow":
            first = today + timedelta(days=1)
        elif view == "this_week":
            first, count = monday, 7
        elif view == "next_week":
            first, count = monday + timedelta(days=7), 7
        elif view in WEEKDAYS:
            first = today + timedelta(days=(WEEKDAYS.index(view) - today.weekday()) % 7)
        last = first + timedelta(days=count - 1)
        state = with_later_repeats(self._load(), first, last, self.now, self.settings)
        self.screen.show_days(state, first, count, self.now, self.settings.on(state))

    def _undo(self) -> None:
        label = self.store.undo()
        if label is None:
            raise Problem("There's nothing to undo.")
        self.screen.print(f"Undid: [italic]{escape(label)}[/italic]")
        state = self._load()
        self.screen.show_day(state, self.now.date(), self.now, self.settings.on(state))

    # Adding

    def _add(self, sentence: str, typed_at: datetime) -> None:
        items, traits = self._understand(sentence, typed_at)
        self._add_items(items, traits, sentence, typed_at)

    def _understand(self, sentence: str, typed_at: datetime) -> tuple[list[Item], list[Traits]]:
        """The new tasks in a sentence, and what clef-flash makes of each."""
        with self._thinking():
            items = self.extractor.new_items(sentence, typed_at)
            # Ask about every item first, so a failure can't leave half a sentence added and saved.
            traits = [self.clef.traits(item.title, sentence) for item in items]
        for item in items:
            if item.date == typed_at.date() and not names_today(sentence, item.date):
                item.date = None  # the model filled it in, so the task may overflow
        return items, traits

    def _add_items(
        self, items: list[Item], traits: list[Traits], sentence: str, typed_at: datetime
    ) -> None:
        calendar = self._calendar()
        original = calendar.original
        added, notes = [], []
        for position, item in enumerate(items):
            try:
                outcome = self._add_item(calendar, item, traits[position], typed_at)
            except (Problem, CloudError) as problem:
                if len(items) == 1:
                    raise
                self.screen.print(f"{escape(item.title)} was not added: {escape(str(problem))}")
                continue
            if outcome:
                added.append(outcome.task.id)
                notes += [note for note in outcome.notes if note not in notes]
                calendar = Calendar(outcome.state, self.now, self.settings, self.asker)
        if not added:
            return

        # One sentence is one change, however many tasks it holds.
        state = calendar.original
        self.store.save(state, label=sentence)
        for task_id in added:
            task = state.tasks[task_id]
            verb = "Added repeating" if task.series_id else "Added"
            show_change(self.screen, verb, Outcome(state, task), self.now)
            if task.series_id:
                self.screen.print(f"  On {self._days(state, state.series[task.series_id])}.")
        for note in notes:
            self.screen.print(f"  {escape(note)}")
        moved = moves_between(original, state)
        self._show_changed(original, state, moved, [state.tasks[i] for i in added])

    def _add_item(
        self, calendar: Calendar, item: Item, traits: Traits, typed_at: datetime
    ) -> Outcome | None:
        new = self._build(item, traits, typed_at)
        if new is None:
            return None
        if isinstance(new, Series):
            outcome = calendar.add_series(new)
        else:
            urgent = bool(traits.urgent.value) and not (new.fixed_start or new.wanted)
            outcome = calendar.add(new, urgent=urgent)
        if outcome is None:
            self.screen.print(f"{escape(item.title)} was not added. Nothing was changed.")
        return outcome

    def _build(self, item: Item, traits: Traits, typed_at: datetime) -> Task | Series | None:
        """The task or routine that an item describes, asking for what is missing."""
        guesses = []

        def settle(name: str, stated, guess: Guess):
            if stated is not None:
                return stated
            if not self._is_sure(guess):
                guesses.append(name)
            return guess.value

        values = {
            "title": item.title,
            "priority": settle("priority", item.priority, traits.priority),
            "guesses": guesses,
        }
        if traits.reminder.value and not item.duration_minutes:
            values["kind"] = "reminder"
            item.start_time = item.start_time or item.after_time  # it needs one moment
            guesses.clear()
            if not self._ask_when(item, typed_at):
                self.screen.print(f"{escape(item.title)} was not added, as it has no time.")
                return None
        else:
            stated = None if item.unbreakable is None else not item.unbreakable
            if item.max_part_minutes:
                stated = True
            values["demand"] = settle("demand", item.demand, traits.demand)
            values["splittable"] = stated is not False
            values["max_chunk"] = item.max_part_minutes
            values["duration"] = item.duration_minutes or self._ask_duration(item.title)
            if not values["duration"]:
                self.screen.print(f"{escape(item.title)} was not added, as it has no duration.")
                return None

        if item.repeat_days:
            if item.movable and values.get("kind") != "reminder" and item.start_time:
                item.after_time, item.start_time = item.start_time, None
            return Series(
                0,
                days=item.repeat_days,
                start_date=item.date or typed_at.date(),
                until=item.repeat_until,
                start=item.start_time,
                after=item.after_time,
                before=item.before_time,
                **values,
            )
        task = Task(0, deadline=self._deadline(item), **values)
        self._set_time(task, item, typed_at)
        if item.movable and task.kind == "task" and task.fixed_start:
            task.wanted, task.fixed_start = task.fixed_start, None
            task.after, task.before = item.after_time, item.before_time
            if item.date:
                task.not_before, task.not_after = day_start(item.date), day_end(item.date)
        return task

    def _days(self, state: State, series: Series) -> str:
        """The days a repeat really landed on, so a misread sentence is easy to spot."""
        if series.until:
            days = [
                t.occurrence
                for t in state.tasks.values()
                if t.series_id == series.id and t.status == "active"
            ]
            if len(days) <= 7:
                return ", ".join(f"{day:%a %-d %b}" for day in sorted(days))
        end = f" until {series.until:%a %-d %b}" if series.until else ""
        if len(series.days) == 7:
            return f"every day{end}"
        return "every " + ", ".join(WEEKDAYS[day][:3].capitalize() for day in series.days) + end

    def _ask_duration(self, title: str) -> int | None:
        question = f"How long will {title} take?"
        for _ in range(2):
            answer = self.asker.ask(question)
            if not answer:
                return None
            if minutes := parse_duration(answer):
                return minutes
            question = "I need a length of time, like 45 min or 1h30:"
        return None

    def _ask_when(self, item: Item, typed_at: datetime) -> bool:
        """Make sure a reminder has a time, asking if needed."""
        if item.start_time is None:
            day = f" on {item.date:%A}" if item.date else ""
            answer = self.asker.ask(f"When should I remind you about {item.title}{day}?")
            if not answer:
                return False
            with self._thinking():
                found = self.extractor.changes(f"Remind me {answer}", typed_at)
            item.start_time = found.start_time
            item.date = found.date or item.date
            item.repeat_days = item.repeat_days or found.repeat_days
        return item.start_time is not None

    def _deadline(self, item: Item) -> datetime | None:
        if item.deadline_time and not item.deadline_date:
            item.deadline_date = item.date or self.now.date()
        if not item.deadline_date:
            return None
        if item.deadline_time:
            deadline = datetime.combine(item.deadline_date, item.deadline_time)
        else:
            deadline = self.settings.end_of_hours(item.deadline_date)
        if deadline <= self.now:
            raise Problem(f"its deadline, {deadline:%a %d %b %-I:%M %p}, has already passed.")
        return deadline

    def _set_time(self, task: Task, item: Item, typed_at: datetime) -> None:
        if item.start_time:
            day = item.date or typed_at.date()
            task.fixed_start = datetime.combine(day, item.start_time)
            if not item.date and task.fixed_start < typed_at:
                task.fixed_start += timedelta(days=1)
            return
        task.after, task.before = item.after_time, item.before_time
        if item.date:
            task.not_before, task.not_after = day_start(item.date), day_end(item.date)
            closes = task.not_after
            if item.before_time:
                closes = datetime.combine(item.date, item.before_time)
            if closes <= self.now:
                raise Problem("that time has already passed.")

    # What is happening right now

    def _closes(self) -> datetime:
        today = self.now.date()
        return self.settings.on(self.store.load()).end_of_hours(today)

    def _complete_aside(self, kind: str, sentence: str) -> Aside:
        """Fill in the details of a remark that clef-flash understood."""
        aside = Aside(kind)
        if kind == PAUSE:
            aside.title, aside.minutes = break_name(sentence), find_length(sentence)
        elif kind == LOST:
            aside.since = read_since(sentence, self.now) or read_lost_length(sentence, self.now)
            if not aside.since:
                answer = self.asker.ask("Since when?")
                aside.since = read_since(f"since {answer}", self.now) if answer else None
        elif kind == HOURS:
            aside.end = read_end(sentence, self.now, self._closes())
        return aside

    def _aside(self, aside: Aside, sentence: str) -> None:
        calendar = self._calendar()
        if aside.kind == PAUSE:
            if not aside.minutes:
                answer = self.asker.ask(
                    "How long for? Press Enter if you don't know, then say \"i'm back\" later."
                )
                aside.minutes = parse_duration(answer or "")
            outcome = calendar.pause(aside.title, aside.minutes)
            if aside.minutes:
                until = self.now + timedelta(minutes=aside.minutes)
                self.screen.print(f"{aside.title} until {until:%-I:%M %p}. The rest moves back.")
            else:
                self.screen.print(f'{aside.title}. Everything waits until you say "i\'m back".')
            outcome.task = None
        elif aside.kind == BACK:
            outcome = calendar.back()
            self.screen.print("Welcome back. Here's the plan from now:")
        elif aside.kind == LOST:
            if not aside.since:
                raise Problem('I couldn\'t tell since when. Try "i did nothing since 3".')
            kept = None
            if aside.kept:
                tasks = [
                    t
                    for t in recent(calendar.state, self.now)
                    if any(b.end > aside.since for b in calendar.state.blocks_of(t.id))
                ]
                kept = self._find(aside.kept, tasks, calendar.state)
            outcome = calendar.lose_time(aside.since, kept)
            self.screen.print("No problem. Here's the plan from now:")
        else:
            if not aside.end:
                raise Problem('I couldn\'t tell until when. Try "i can work till 11 today".')
            outcome = calendar.work_until(aside.end)
            day = (aside.end - timedelta(minutes=1)).date()
            name = "Today" if day == self.now.date() else f"{day:%A}"
            end = "midnight" if aside.end.time() == time() else f"{aside.end:%-I:%M %p}"
            self.screen.print(f"{name} now runs until {end}.")
        self._finish("", outcome, sentence)

    # Changing and reporting

    def _find(self, sentence: str, tasks: list[Task], state: State, all_today=False):
        """The task a sentence is about, chosen by clef-flash from the likeliest ones."""
        if not tasks:
            raise Problem("There's nothing on the calendar that fits.")
        words = set(re.findall(r"\w+", sentence.lower())) or {""}

        ranked = sorted(
            enumerate(tasks), key=lambda pair: (-_likeness(pair[1].title, words), pair[0])
        )
        shortlist = {
            f"entry_{task.id}": self._describe(task, state) for _, task in ranked[:MAX_ENTRIES]
        }
        with self._thinking():
            guess = self.clef.which(sentence, shortlist, allow_all_today=all_today)
        if guess.value is None:
            raise Problem("I couldn't find that on the calendar. Try using its exact name.")
        if guess.value == ALL_TODAY:
            return ALL_TODAY
        if not self._is_sure(guess):
            self.screen.print(f"I took that to mean {escape(shortlist[guess.value])}?")
        return state.tasks[int(guess.value.removeprefix("entry_"))]

    def _describe(self, task: Task, state: State) -> str:
        title = shorten(task.title, 40, placeholder="...")
        blocks = state.blocks_of(task.id)
        start = blocks[-1].start if blocks else task.fixed_start
        if not start:
            return f"{title}, no slot"
        days = (start.date() - self.now.date()).days
        near = {-1: ", yesterday", 0: ", today", 1: ", tomorrow"}.get(days, "")
        return f"{title}, {start:%a %-d %b %-I:%M %p}{near}"

    def _change(self, sentence: str, typed_at: datetime, whole_series: bool) -> None:
        if re.search(r"\beverything\b|\ball (?:my |the )?(?:tasks|events|plans)\b", sentence, re.I):
            raise Problem("I can only change one task at a time. Try naming it.")
        calendar = self._calendar()
        just_over = [
            t
            for t in recent(calendar.state, self.now)
            if t.status == "done"
            and calendar.state.blocks_of(t.id)[-1].end >= self.now - timedelta(hours=1)
        ]
        tasks = upcoming(calendar.state, self.now) + just_over
        task = self._find(sentence, tasks, calendar.state)
        with self._thinking():
            item = self.extractor.changes(sentence, typed_at)
        change = Change(
            title=item.title,
            day=item.date,
            start=item.start_time,
            after=item.after_time,
            before=item.before_time,
            duration=item.duration_minutes,
            extra=item.extra_minutes,
            deadline=self._deadline(item),
            priority=item.priority,
            demand=item.demand,
            splittable=None if item.unbreakable is None else not item.unbreakable,
            max_part=item.max_part_minutes,
            movable=item.movable or None,
            days=item.repeat_days,
            until=item.repeat_until,
        )
        if task.series_id and (whole_series or change.days or change.until):
            outcome = calendar.change_series(task.series_id, change)
            verb = "Changed every"
        else:
            change.days = change.until = None
            outcome = calendar.change(task.id, change)
            verb = "Changed"
        self._finish(verb, outcome, sentence)

    def _cancel(self, sentence: str, typed_at: datetime, whole_series: bool) -> None:
        calendar = self._calendar()
        task = self._find(sentence, upcoming(calendar.state, self.now), calendar.state)
        if task.series_id and whole_series:
            title = task.title
            self._finish("", calendar.cancel_series(task.series_id), sentence)
            self.screen.print(f"Stopped every [bold]{escape(title)}[/bold] from now on.")
        else:
            self._finish("Cancelled", calendar.cancel(task.id), sentence)

    def _clear(self, sweep: Sweep | str, sentence: str) -> None:
        """Cancel many things at once, as one undoable change."""
        if isinstance(sweep, str):
            raise Problem(
                f"I didn't clear anything, because I didn't understand \"{sweep}\"."
                ' Try "clear everything after 3 tomorrow".'
            )
        calendar = self._calendar()
        state = calendar.state
        start, end = span_of(sweep, self.now)
        named = [b for b in (sweep.after, sweep.before) if isinstance(b, str)]
        if named and not sweep.day_named:  # the day is the one that thing is on
            blocks = self._named(named[0], state, day_start(self.now.date()), None)
            sweep.first = sweep.last = blocks[0].start.date()
            start, end = span_of(sweep, self.now)
        whole_days = day_start(sweep.first), end
        said = []
        if sweep.after:
            if isinstance(sweep.after, str):
                moment = self._named(sweep.after, state, *whole_days)[-1].end
            else:
                moment = datetime.combine(sweep.first, sweep.after)
            start = max(start, moment)
            said.append(f"after {moment:%-I:%M %p}")
        if sweep.before is not None:
            if isinstance(sweep.before, str):
                moment = self._named(sweep.before, state, *whole_days)[0].start
            else:
                moment = datetime.combine(sweep.last, sweep.before)
                if sweep.before == time():
                    moment = end
            end = min(end, moment)
            said.append(f"before {moment:%-I:%M %p}")
        keep = {
            block.task_id for name in sweep.kept for block in self._named(name, state, *whole_days)
        }
        under_way = not sweep.after and sweep.first <= self.now.date()
        outcome = calendar.clear(start, end, keep, under_way)
        day = day_name(sweep.first, self.now.date())
        if sweep.last > sweep.first:
            day += f" to {sweep.last:%a %-d %b}"
        titles = escape(", ".join(outcome.cleared))
        self.screen.print(f"Cleared {' '.join([day, *said])}: [bold]{titles}[/bold].")
        outcome.moved = [m for m in outcome.moved if m.task.status in ("active", "waiting")]
        self._finish("", outcome, sentence)
        if not outcome.moved:
            self.screen.undo_hint()

    def _named(self, name: str, state: State, start: datetime, end: datetime | None):
        """The blocks of the thing with this name in a stretch of time, on its first day there."""
        blocks = sorted(
            (
                b
                for b in state.blocks
                if b.state != "missed"
                and b.start >= start
                and (end is None or b.start < end)
                and state.tasks[b.task_id].status in ("active", "waiting", "done")
            ),
            key=lambda b: b.start,
        )
        words = set(re.findall(r"\w+", name))
        scores = {b.task_id: _likeness(state.tasks[b.task_id].title, words) for b in blocks}
        best = max(scores.values(), default=0)
        if best < CLOSE_ENOUGH:
            raise Problem(f"I didn't clear anything, because I couldn't find {name} then.")
        found = [b for b in blocks if scores[b.task_id] == best]
        return [b for b in found if b.start.date() == found[0].start.date()]

    def _done(self, sentence: str, typed_at: datetime, whole_series: bool) -> None:
        calendar = self._calendar()
        started = recent(calendar.state, self.now)
        tasks = started + [t for t in upcoming(calendar.state, self.now) if t not in started]
        task = self._find(sentence, tasks, calendar.state)
        self._finish("Finished", calendar.done(task.id), sentence)

    def _missed(self, sentence: str, typed_at: datetime, partly: bool) -> None:
        calendar = self._calendar()
        tasks = recent(calendar.state, self.now)
        # Later tasks are offered too, so naming one gets "hasn't started yet", not a wrong match.
        later = [t for t in upcoming(calendar.state, self.now) if t not in tasks]
        found = self._find(sentence, tasks + later, calendar.state, all_today=True)
        if found == ALL_TODAY:
            self._missed_all(
                calendar, _started_on(calendar.state, tasks, self.now.date()), sentence
            )
            return
        fraction, remaining = 0.0, None
        if partly:
            with self._thinking():
                item = self.extractor.changes(sentence, typed_at)
            fraction = item.done_fraction or 0.0
            remaining = item.remaining_minutes or item.extra_minutes
        self._finish_missed(calendar.missed(found.id, fraction, remaining), sentence)

    def _finish_missed(self, outcome: Outcome | None, sentence: str) -> bool:
        verbs = {"done": "Finished", "cancelled": "Dropped", "skipped": "No problem. Skipped"}
        verb = verbs.get(outcome.task.status if outcome else "", "No problem. Back in the plan:")
        return self._finish(verb, outcome, sentence)

    def _missed_all(self, calendar: Calendar, tasks: list[Task], sentence: str) -> None:
        """One undoable change that covers several tasks."""
        if not tasks:
            raise Problem("Nothing on today's plan has started yet.")
        original, notes = calendar.original, []
        for task in tasks:
            outcome = calendar.missed(task.id)
            if outcome:
                notes += outcome.notes
                state = outcome.state
            else:
                state = calendar.original  # they left this one as it was
            calendar = Calendar(state, self.now, self.settings, self.asker)
        outcome = Outcome(calendar.state, None, moves_between(original, calendar.state), notes)
        self.screen.print("No problem. Here's the new plan:")
        self._finish("", outcome, sentence)


def _likeness(title: str, words: set[str]) -> float:
    """How much of the title appears among the words, allowing for typos."""
    scores = [
        max(SequenceMatcher(None, part, word).ratio() for word in words)
        for part in re.findall(r"\w+", title.lower())
    ]
    return sum(scores) / len(scores) if scores else 0


def _plan_of(state: State, day: date) -> list[tuple]:
    """The day's blocks, to tell whether its timetable changed."""
    return sorted(
        (b.start, b.end, state.tasks[b.task_id].title)
        for b in state.blocks
        if b.state != "missed" and b.start.date() == day
    )


def _started_on(state: State, tasks: list[Task], day: date) -> list[Task]:
    """Those of the tasks with time on this day, earliest first."""
    today = [t for t in tasks if any(b.start.date() == day for b in state.blocks_of(t.id))]
    return today[::-1]
