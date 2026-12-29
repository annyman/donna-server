"""Whole sentences through the app, with stand-ins for the two models' HTTP replies."""

import contextlib
import io
import json
import re
from datetime import time, timedelta

import httpx
import pytest
from conftest import MONDAY, FakeAsker

from donna.agenda import day_blocks, day_name
from donna.app import Donna
from donna.config import Credentials, Settings
from donna.decide import Clef
from donna.extract import Extractor, Item, heed_bounds, heed_movable, parse_duration
from donna.store import Store

CREDENTIALS = Credentials(
    "key", "https://cloud.test/v1", "small", "none", "http://ollama.test", "clef"
)

# From a real failure: a request of 1587 characters came to 755 tokens.
CHARS_PER_TOKEN = 2.1


class TextScreen:
    """The least a client could show, for reading in tests."""

    def __init__(self, output):
        self.output = output

    def say(self, text, detail=False):
        print("  " * detail + text, file=self.output)

    def thinking(self):
        return contextlib.nullcontext()

    def can_undo(self):
        print('  To take this back: donna "undo"', file=self.output)

    def changed(self, ids):
        pass

    def show_day(self, state, day, now, settings):
        print(f"\n{day_name(day, now.date())}", file=self.output)
        for task in state.tasks.values():
            if task.kind == "reminder" and task.fixed_start.date() == day:
                print(f"  Reminder: {task.title}", file=self.output)
        for block in day_blocks(state, day):
            task = state.tasks[block.task_id]
            parts = [b for b in state.blocks_of(task.id) if b.state != "missed"]
            part = f" (part {parts.index(block) + 1} of {len(parts)})" if len(parts) > 1 else ""
            times = f"{block.start:%-I:%M %p} - {block.end:%-I:%M %p}"
            print(f"  {times}  {task.title}{part}", file=self.output)

    def show_days(self, state, first, count, now, settings):
        for n in range(count):
            self.show_day(state, first + timedelta(days=n), now, settings)


class Rig:
    def __init__(self):
        self.now = MONDAY
        self.clef = {}  # question name -> answer; unset questions get a safe default
        self.items = [{}]
        self.cloud_status = 200
        self.refused = set()  # request settings the model doesn't take
        self.cloud_requests = []
        self.clef_requests = []
        self.asker = FakeAsker()
        self.store = Store(":memory:")
        self.output = io.StringIO()
        self.donna = Donna(
            self.store,
            Settings(),
            Clef(CREDENTIALS, httpx.Client(transport=httpx.MockTransport(self._ollama))),
            Extractor(CREDENTIALS, httpx.Client(transport=httpx.MockTransport(self._cloud))),
            TextScreen(self.output),
            self.asker,
            clock=lambda: self.now,
        )

    def _ollama(self, request):
        body = json.loads(request.content)
        self.clef_requests.append(len(request.content))
        if self.clef is None:
            raise httpx.ConnectError("off")
        if len(request.content) / CHARS_PER_TOKEN > 512:
            message = "input (755 tokens) is too large to process. increase the physical batch size"
            return httpx.Response(500, json={"error": {"code": 500, "message": message}})
        answers = {}
        for name, question in body["questions"].items():
            value = self.clef.get(name)
            confidence = 0.95
            if isinstance(value, tuple):
                value, confidence = value
            if question["type"] == "choice":
                options = list(question["criteria"])
                assert 2 <= len(options) <= 26
                if name == "entry" and value and value not in options:
                    value = next(k for k, v in question["criteria"].items() if v.startswith(value))
                value = value or options[0]
                answers[name] = {
                    "type": "choice",
                    "choice": value,
                    "probabilities": {value: confidence},
                    "confidence": confidence,
                }
            elif question["type"] == "noul":
                yes = confidence if value else 1 - confidence
                answers[name] = {"type": "noul", "noul": yes}
            else:
                assert isinstance(question["criteria"], list)
                score = 1 if value is None else value
                answers[name] = {"type": "score", "score": score, "confidence": confidence}
        return httpx.Response(200, json={"model": "clef", "answers": answers})

    def _cloud(self, request):
        if self.cloud_status is None:
            raise httpx.ConnectError("offline")
        body = json.loads(request.content)
        self.cloud_requests.append(body)
        if self.refused & body.keys():
            return httpx.Response(400, json={"error": {"message": "unknown setting"}})
        content = self.items if isinstance(self.items, str) else json.dumps({"items": self.items})
        if self.cloud_status >= 400:
            error = {"code": "NOPE", "message": "The provider's own reason."}
            return httpx.Response(self.cloud_status, json={"success": False, "error": error})
        return httpx.Response(
            self.cloud_status, json={"choices": [{"message": {"content": content}}]}
        )

    def say(self, sentence, items=None, answers=(), **clef):
        if self.clef is not None:
            self.clef = {"intent": "add", "splittable": True, **clef}
        if items is not None:
            self.items = items
        self.asker.answers = list(answers)
        self.output.truncate(0)
        self.output.seek(0)
        self.ok = self.donna.run(sentence)
        return self.output.getvalue()


@pytest.fixture
def rig():
    return Rig()


READ = {"title": "read", "duration_minutes": 60}


def test_adding_a_task(rig):
    out = rig.say("read for an hour", [READ])
    assert "Added Read: Today, Mon 28 Dec, 9:00 AM - 10:10 AM." in out
    assert "Priority: Medium   Load: Medium" in out


def test_viewing_and_undo_work_with_no_models_at_all(rig):
    rig.say("read", [READ])
    rig.clef = rig.cloud_status = None
    assert "Read" in rig.say("what's today?")
    assert "Undid: read" in rig.say("Undo!")
    assert "Read" not in rig.say("")


def test_other_ways_of_asking_to_see_the_calendar_need_no_cloud(rig):
    rig.cloud_status = None
    out = rig.say("so how is wednesday looking", intent="view", view="wednesday")
    assert "Wednesday 30 Dec" in out


def days_shown(out):
    return re.findall(r"^(?:\w+, )?(?:\w+) (\d+ \w{3})$", out, flags=re.MULTILINE)


@pytest.mark.parametrize(
    ("sentence", "view"),
    [
        ("gimme the schedule for next to next week", "other"),
        ("gimme the schedule for next to next week", "next_week"),
        ("show me the week after next", "next_week"),
        ("gimme the schedule for 4th jan week", "other"),
        ("what's on in the week of January 6th", "other"),
    ],
)
def test_a_later_week_is_shown_without_the_cloud(rig, sentence, view):
    rig.now -= timedelta(days=2)  # Saturday 26 December
    rig.cloud_status = None
    out = rig.say(sentence, intent="view", view=view)
    assert days_shown(out) == [f"{day} Jan" for day in range(4, 11)]


def test_other_days_are_read_by_the_cloud(rig):
    rig.items = '{"first": "2027-01-04", "last": "2027-01-06"}'
    out = rig.say("show me the first three days back at work", intent="view", view="other")
    assert days_shown(out) == ["4 Jan", "5 Jan", "6 Jan"]


def test_a_view_that_names_no_day_says_so(rig):
    rig.items = '{"first": null, "last": null}'
    out = rig.say("show me the thing", intent="view", view="other")
    assert "couldn't tell which days" in out and len(rig.cloud_requests) == 1


def test_a_very_long_view_is_cut_short(rig):
    rig.items = '{"first": "2027-01-01", "last": "2027-12-31"}'
    out = rig.say("show me all of next year", intent="view", view="other")
    assert "365 days" in out and len(days_shown(out)) == 31


def test_routines_show_in_weeks_beyond_those_planned_and_are_not_saved(rig):
    gym = {**READ, "title": "gym", "start_time": "18:00", "repeat_days": ["mon"]}
    rig.say("gym on mondays", [gym])
    before = rig.store.load()
    out = rig.say("the week of 1 march", intent="view", view="other")
    assert "6:00 PM - 7:00 PM" in out
    assert rig.store.load() == before


def test_a_missing_duration_is_asked_for(rig):
    out = rig.say("read", [{"title": "read"}], answers=["1h30"])
    assert "9:00 AM - 10:50 AM" in out


def test_no_duration_means_no_task(rig):
    out = rig.say("read", [{"title": "read"}])
    assert "not added" in out
    assert rig.store.load().tasks == {}


def test_a_reminder_without_a_time_asks_when(rig):
    rig.say("remind me to call mum", [{"title": "call mum"}], reminder=True)
    assert "When should I remind you about Call mum?" in rig.asker.asked[0][0]
    assert rig.store.load().tasks == {}


def test_a_reminder_shows_on_the_day(rig):
    item = {"title": "call mum", "date": "2026-12-28", "start_time": "11:00"}
    rig.say("remind me to call mum at 11", [item], reminder=True)
    assert "Reminder: Call mum" in rig.say("today")


def test_unsure_guesses_are_marked_and_can_be_corrected(rig):
    out = rig.say("read", [READ], demand=(2, 0.4))
    assert "Priority: Medium   Load: High ?" in out
    out = rig.say("reading is easy", [{"demand": "low"}], intent="change", entry="Read")
    assert "Load: Low" in out
    assert "?" not in out


def test_a_stated_priority_beats_the_guess(rig):
    out = rig.say("read, high priority", [{**READ, "priority": "high"}], priority=(0, 0.3))
    assert "Priority: High " in out
    assert "?" not in out


def test_a_time_that_has_passed_today_means_tomorrow(rig):
    out = rig.say("run at 8", [{**READ, "title": "run", "start_time": "08:00"}])
    assert "Tomorrow, Tue 29 Dec, 8:00 AM - 9:00 AM" in out


def test_by_friday_means_the_end_of_fridays_hours(rig):
    rig.say("essay by friday", [{**READ, "deadline_date": "2027-01-01"}])
    assert rig.store.load().tasks[1].deadline == MONDAY + timedelta(days=4, hours=12)


def test_several_tasks_in_one_sentence(rig):
    rig.say("read and write", [READ, {"title": "write", "duration_minutes": 30}])
    assert [t.title for t in rig.store.load().tasks.values()] == ["Read", "Write"]


def test_missing_a_repeat_skips_it(rig):
    gym = {**READ, "title": "gym", "start_time": "18:00", "repeat_days": ["mon", "wed", "fri"]}
    rig.say("gym mon wed fri at 6", [gym])
    rig.now = MONDAY + timedelta(days=1)
    out = rig.say("I didn't go to the gym", intent="missed", entry="Gym")
    assert "Skipped Gym" in out
    assert "Gym" not in rig.say("today")


def test_missing_everything_today_is_one_undoable_change(rig):
    rig.say("read", [READ])
    rig.say("write", [{"title": "write", "duration_minutes": 60}])
    rig.now += timedelta(hours=3)
    out = rig.say("I did nothing today", intent="missed", entry="all_today")
    assert "12:00 PM - 1:10 PM" in out and "1:25 PM - 2:35 PM" in out
    rig.say("undo")
    assert all(b.start.hour < 12 for b in rig.store.load().blocks)


def test_missing_something_that_has_not_started_is_explained(rig):
    rig.say("run at 6", [{**READ, "title": "run", "start_time": "18:00"}])
    assert "Run hasn't started yet" in rig.say("missed my run", intent="missed", entry="Run")


def test_half_done(rig):
    rig.say("read", [{**READ, "duration_minutes": 120}])
    rig.now += timedelta(hours=3)
    out = rig.say(
        "half done", [{"done_fraction": 0.5}], intent="missed", partly_done=True, entry="Read"
    )
    assert "12:00 PM - 1:10 PM" in out


def test_stopping_a_routine(rig):
    rig.say("gym daily", [{**READ, "title": "gym", "repeat_days": ["mon", "tue"]}])
    out = rig.say("stop gym", intent="cancel", entry="Gym", whole_series=True)
    assert "Stopped every Gym" in out
    assert "Gym" not in rig.say("week")


def test_a_clash_answered_with_nothing_changes_nothing(rig):
    rig.say("class", [{**READ, "title": "class", "start_time": "15:00"}])
    dentist = {**READ, "title": "dentist", "start_time": "15:30"}
    out = rig.say("dentist", [dentist])
    assert "Nothing was changed." in out
    assert len(rig.store.load().tasks) == 1


# When a model is out of reach


@pytest.mark.parametrize(
    "status, words",
    [(401, "refused your key"), (402, "can't pay for the model small"), (500, "500")],
)
def test_cloud_errors_are_explained(rig, status, words):
    rig.cloud_status = status
    out = rig.say("read", [READ])
    assert words in out
    assert "The provider's own reason." in out


def test_typing_a_saved_sentence_again_adds_it_once(rig):
    rig.cloud_status = None
    rig.say("read", [READ])
    rig.say("read", [READ])
    assert len(rig.store.inbox()) == 1
    rig.cloud_status = 200
    rig.say("Read", [READ])
    assert len(rig.store.load().tasks) == 1
    assert rig.store.inbox() == []


def test_offline_sentences_are_saved(rig):
    rig.cloud_status = None
    out = rig.say("read tomorrow", [READ])
    assert "saved your sentence" in out
    assert not rig.ok
    assert len(rig.store.inbox()) == 1


def test_a_bad_answer_is_retried_then_reported(rig):
    out = rig.say("read", "not json")
    assert len(rig.cloud_requests) == 2
    assert "I couldn't use the cloud model's answer" in out
    assert rig.store.inbox() == []


def test_the_cloud_model_is_told_not_to_overthink(rig):
    rig.say("read", [READ])
    assert rig.cloud_requests[0]["reasoning_effort"] == "none"


@pytest.mark.parametrize("refused", [{"reasoning_effort"}, {"response_format", "reasoning_effort"}])
def test_models_that_refuse_a_setting_still_work(rig, refused):
    rig.refused = refused
    assert "Added Read" in rig.say("read", [READ])
    assert not refused & rig.cloud_requests[-1].keys()


@pytest.mark.parametrize(
    "wrapping",
    ["```json\n%s\n```", "<think>maybe {this}?</think>\n%s", "Here it is:\n%s\nAnything else?"],
)
def test_json_is_found_inside_other_text(rig, wrapping):
    reply = wrapping % json.dumps({"items": [READ]})
    assert "Added Read" in rig.say("read", reply)
    assert len(rig.cloud_requests) == 1


EXERCISE = {"title": "exercise", "start_time": "19:00", "duration_minutes": 60}


@pytest.mark.parametrize(
    "answer",
    [
        json.dumps(EXERCISE),
        json.dumps([EXERCISE]),
        json.dumps({"items": EXERCISE}),
        json.dumps({"items": [{**EXERCISE, "start_time": "7pm"}]}),
        json.dumps({"items": [{**EXERCISE, "start_time": "7:00 PM"}]}),
        json.dumps({"items": [{**EXERCISE, "start_time": "19:00:00"}]}),
        json.dumps({"items": [{**EXERCISE, "start_time": "2026-12-28T19:00:00"}]}),
        json.dumps({"items": [{**EXERCISE, "date": "today", "duration_minutes": "1 hour"}]}),
        json.dumps({"items": [{**EXERCISE, "date": "null", "priority": "unsure", "demand": 3}]}),
        json.dumps({"items": [{**EXERCISE, "repeat_days": [], "done_fraction": 0}]}),
    ],
)
def test_loosely_formatted_answers_are_understood(rig, answer):
    out = rig.say("i need to exercise from 7pm for 1 hr", answer)
    assert "Added Exercise: Today, Mon 28 Dec, 7:00 PM - 8:00 PM." in out
    assert len(rig.cloud_requests) == 1


def test_a_time_that_makes_no_sense_is_not_dropped(rig):
    out = rig.say("exercise at 7", [{**EXERCISE, "start_time": "evening-ish"}])
    assert "start_time can't be 'evening-ish'" in out
    assert rig.store.load().tasks == {}


@pytest.mark.parametrize(
    "days, count", [("daily", 7), ("weekdays", 5), ("mon, wed and fri", 3), (["Monday"], 1)]
)
def test_repeat_days_can_be_words(rig, days, count):
    rig.say("exercise", [{**EXERCISE, "repeat_days": days}])
    assert len(rig.store.load().series[1].days) == count


DRAW = {"title": "draw", "start_time": "19:20", "priority": "low", "demand": "low"}


@pytest.mark.parametrize(
    "items",
    [
        # One object, as asked
        [{**DRAW, "date": "2026-12-29", "repeat_days": ["tue", "wed", "thu"]}],
        # One object per day
        [{**DRAW, "date": f"2026-12-{day}"} for day in (29, 30, 31)],
        # One per day, each repeating on the wrong days: what really happened
        [{**DRAW, "date": f"2026-12-{day}", "repeat_days": ["wed", "thu"]} for day in (29, 30, 31)],
    ],
)
def test_the_next_three_days_is_one_routine(rig, items):
    if "repeat_days" in items[0]:
        items = [{**item, "repeat_until": "2026-12-31"} for item in items]
    out = rig.say("draw everyday at 7:20 pm for the next 3 days, not today", items, ["20 mintues"])
    assert len(rig.asker.asked) == 1
    assert "On Tue 29 Dec, Wed 30 Dec, Thu 31 Dec." in out
    state = rig.store.load()
    assert [f"{b.start:%d %H:%M} {b.minutes}" for b in state.blocks] == [
        "29 19:20 20",
        "30 19:20 20",
        "31 19:20 20",
    ]
    assert len(state.series) == 1


def test_weekly_days_listed_apart_are_one_routine(rig):
    gym = {**READ, "title": "gym", "start_time": "18:00"}
    out = rig.say("gym", [{**gym, "repeat_days": [day]} for day in ("mon", "fri")])
    assert "On every Mon, Fri." in out
    assert len(rig.store.load().series) == 1


def test_the_same_thing_at_different_times_stays_apart(rig):
    walk = {"title": "walk", "duration_minutes": 20, "date": "2026-12-29"}
    rig.say("walk", [{**walk, "start_time": "09:00"}, {**walk, "start_time": "18:00"}])
    state = rig.store.load()
    assert len(state.tasks) == 2 and not state.series


def test_adding_the_same_routine_again_is_refused(rig):
    gym = {**READ, "title": "gym", "start_time": "18:00", "repeat_days": ["mon"]}
    rig.say("gym on mondays", [gym])
    out = rig.say("gym every monday", [gym])
    assert "Gym is already then" in out
    assert len(rig.store.load().series) == 1


def test_clef_being_off_is_explained_and_the_sentence_kept(rig):
    rig.clef = None
    out = rig.say("read", [READ])
    assert "Is Ollama or llama-server running?" in out
    assert len(rig.store.inbox()) == 1


def test_a_very_long_sentence_is_refused_not_saved(rig):
    out = rig.say("read " * 500, [READ])
    assert "too long for clef-flash" in out
    assert rig.store.inbox() == []


def test_a_crowded_calendar_still_fits_what_clef_can_read(rig):
    for n in range(15):
        title = f"revise chapter {n} of the organic chemistry textbook and write up every note"
        rig.say(title, [{"title": title, "duration_minutes": 5}])
    out = rig.say("cancel chapter 7", intent="cancel", entry="Revise chapter 7 ")
    assert "Cancelled Revise chapter 7 " in out
    assert max(rig.clef_requests) / CHARS_PER_TOKEN < 450  # leaves room for a longer sentence


def test_the_calendar_never_goes_to_the_cloud(rig):
    rig.say("secret plan", [{**READ, "title": "secret plan"}])
    rig.say("read", [READ])
    rig.say("move it to 6", [{"start_time": "18:00"}], intent="change", entry="Read")
    assert "secret" not in json.dumps(rig.cloud_requests[1:]).lower()


def test_long_calendars_fit_in_one_question(rig):
    for n in range(30):
        rig.say(f"task {n}", [{"title": f"chore {n}", "duration_minutes": 5}])
    out = rig.say("cancel chore 29", intent="cancel", entry="Chore 29")
    assert "Cancelled Chore 29" in out


@pytest.mark.parametrize(
    "text, minutes",
    [
        ("2h", 120), ("1h30", 90), ("1.5 hours", 90), ("45 min", 45), ("90", 90),
        ("1 hour and 15 minutes", 75), ("1:15", 75), ("half an hour", 30),
        ("20 mintues", 20), ("2 horus", 120), ("1 month", None),
        ("soon", None), ("", None), ("0", None), ("h", None),
    ],
)  # fmt: skip
def test_durations(text, minutes):
    assert parse_duration(text) == minutes


# The pool


POOL = [
    {"title": "3d modelling", "duration_minutes": 240, "after_time": "13:00"},
    {"title": "gym", "duration_minutes": 60, "after_time": "13:00", "unbreakable": True},
    {"title": "drawing", "duration_minutes": 45},
]


def test_a_dump_of_tasks_is_one_change_with_one_timetable(rig):
    rig.say("college 9 to 1", [{**READ, "title": "college", "start_time": "09:00"}])
    out = rig.say("model, gym and draw", POOL)
    assert out.count("Added ") == 3
    assert out.count("Today, Mon 28 Dec\n") == 1
    assert "1:00 PM - 3:25 PM" in out  # 6 rounds of 20 minutes, and their breaks
    rig.say("undo")
    assert [t.title for t in rig.store.load().tasks.values()] == ["College"]


def test_a_day_the_model_made_up_does_not_stop_overflow(rig):
    rig.say("class", [{"title": "class", "start_time": "09:00", "duration_minutes": 720}])
    read = {**READ, "date": "2026-12-28"}
    out = rig.say("read for an hour", [read])
    assert "Added Read: Tomorrow" in out and not rig.asker.asked
    rig.say("write for an hour today", [{**read, "title": "write"}])
    assert "There isn't room for Write on Mon 28 Dec" in rig.asker.asked[0][0]


def test_a_longest_part_can_be_said(rig):
    rig.say("model 2h max 1h at a time", [{**POOL[0], "max_part_minutes": 60}], splittable=False)
    assert {b.effort for b in rig.store.load().blocks} == {60}


def test_interruptions_need_no_models(rig):
    rig.say("read", [{**READ, "duration_minutes": 120}])
    rig.clef = rig.cloud_status = None
    rig.now += timedelta(hours=1)
    out = rig.say("having lunch now, 40 min")
    assert "Lunch until 10:40 AM" in out
    assert "10:40 AM - 12:05 PM" in out
    rig.now += timedelta(minutes=10)
    assert "Welcome back" in rig.say("I'm back")
    assert "10:10 AM - 11:35 AM" in rig.say("")
    rig.now += timedelta(hours=1)
    assert "from now" in rig.say("i did nothing since 10")
    assert "now runs until 11:00 PM" in rig.say("i can work till 11 today")
    assert rig.ok


def test_a_break_without_a_length_asks_once(rig):
    rig.say("read", [{**READ, "duration_minutes": 120}])
    out = rig.say("taking a break")
    assert "How long for?" in rig.asker.asked[0][0]
    assert 'until you say "i\'m back"' in out
    out = rig.say("having lunch", answers=["20 min"])
    assert "Lunch until 9:20 AM" in out


def test_clef_understands_other_wordings_of_a_break(rig):
    out = rig.say("gonna stuff my face with pizza for 25 min", intent="pause")
    assert "Break until 9:25 AM" in out
    assert not rig.cloud_requests


def test_only_one_thing_done(rig):
    rig.say("read and draw", [READ, {**READ, "title": "drawing"}])
    rig.now += timedelta(hours=5)
    out = rig.say("i only did drawing", entry="Drawing")
    assert "2:00 PM - 3:10 PM" in out
    assert [t.status for t in rig.store.load().tasks.values()] == ["active", "done"]


def sunday(rig):
    """The day from a real report."""
    rig.now = MONDAY - timedelta(days=2) + timedelta(hours=14)
    for title, start, minutes in [
        ("special classes", "09:00", 240),
        ("meeting", "13:30", 30),
        ("playing pool", "14:15", 60),
        ("draw", "19:20", 20),
    ]:
        item = {"title": title, "date": "2026-12-27", "start_time": start}
        rig.say(title, [{**item, "duration_minutes": minutes}])
    rig.clef = rig.cloud_status = None


def planned(rig):
    state = rig.store.load()
    return [state.tasks[b.task_id].title for b in state.blocks]


def test_clearing_after_something_keeps_that_thing(rig):
    sunday(rig)
    out = rig.say("clear everything after special classes tomorrow")
    assert "after 1:00 PM: Draw, Meeting, Playing pool." in out
    assert "off the calendar" not in out  # said once is enough
    assert planned(rig) == ["Special classes"]
    assert "Special classes" in out.split("Tomorrow, Sun 27 Dec\n")[1]  # the new timetable
    rig.say("undo")
    assert len(planned(rig)) == 4


def test_clearing_with_exceptions(rig):
    sunday(rig)
    rig.say("clear tomorrow except the meeting and drwa")
    assert sorted(planned(rig)) == ["Draw", "Meeting"]


@pytest.mark.parametrize(
    "sentence", ["clear everything after yoga tomorrow", "clear everything boring tomorrow"]
)
def test_an_unclear_sweep_clears_nothing(rig, sentence):
    sunday(rig)
    assert "I didn't clear anything" in rig.say(sentence)
    assert len(planned(rig)) == 4


def test_clearing_drops_only_the_parts_in_that_time(rig):
    rig.say("model 4h", [{"title": "model", "duration_minutes": 240}])
    rig.say("clear everything after 11 today")
    state = rig.store.load()
    assert [(b.start.hour, b.effort) for b in state.blocks] == [(9, 120)]
    assert state.tasks[1].duration == 120


def test_clearing_today_stops_what_is_under_way(rig):
    rig.say("read", [READ])
    rig.now += timedelta(minutes=30)
    rig.say("clear my day")
    state = rig.store.load()
    assert state.tasks[1].status == "done" and state.blocks[0].credit == 25


def test_cancelling_shows_the_day_it_was_on(rig):
    sunday(rig)
    rig.clef = {}
    out = rig.say("cancel the meeting", intent="cancel", entry="Meeting")
    assert "Tomorrow, Sun 27 Dec\n" in out


def test_moving_everything_is_refused(rig):
    sunday(rig)
    rig.clef = {}
    out = rig.say("move everything tomorrow to monday", intent="change", entry="Special")
    assert "one task at a time" in out and len(planned(rig)) == 4


MODELLING = {"title": "3d modelling practice", "duration_minutes": 240, "date": "2026-12-28"}


@pytest.mark.parametrize(
    "answer",
    [
        {"start_time": "11:00"},  # what really happened
        {"start_time": "11:00", "after_time": "11:00"},
        {"after_time": "11:00"},
    ],
)
def test_after_a_time_is_not_a_fixed_start(rig, answer):
    gym = {"title": "gym", "duration_minutes": 60, "date": "2026-12-28", "start_time": "13:00"}
    rig.say("add gym for 1h after 1 pm today", [{**gym, "unbreakable": True}])
    rig.say("add 3d modelling practice for 4 hours today after 11 am", [{**MODELLING, **answer}])
    assert not rig.asker.asked
    state = rig.store.load()
    assert not any(t.fixed_start for t in state.tasks.values())
    times = {
        t.title: [f"{b.start:%H:%M}" for b in state.blocks_of(t.id)] for t in state.tasks.values()
    }
    assert times == {"3d modelling practice": ["11:00", "14:15", "16:50"], "Gym": ["13:00"]}


@pytest.mark.parametrize(
    "sentence, start, field",
    [
        ("gym after 1", "13:00", "after_time"),
        ("gym after 1:30 pm", "13:30", "after_time"),
        ("gym before 6 pm", "18:00", "before_time"),
        ("gym not before 6", "18:00", "after_time"),
        ("gym at 1", "13:00", "start_time"),
        ("gym at 1, drawing after 1", "13:00", "start_time"),
        ("gym at 6 the day after 6 jan", "18:00", "start_time"),
        ("gym after 1 am", "13:00", "start_time"),
        ("gym from 5 to 6", "17:00", "start_time"),
    ],
)
def test_limits_and_exact_times_are_told_apart(sentence, start, field):
    item = heed_bounds(Item(title="Gym", start_time=time.fromisoformat(start)), sentence)
    found = [n for n in ("start_time", "after_time", "before_time") if getattr(item, n)]
    assert found == [field]


def test_a_reminder_after_a_time_comes_at_that_time(rig):
    out = rig.say(
        "remind me to call mum after 5",
        [{"title": "call mum", "start_time": "17:00"}],
        reminder=True,
    )
    assert "5:00 PM" in out


def test_a_fixed_task_only_moves_if_it_stops_being_fixed(rig):
    gym = {"title": "gym", "duration_minutes": 60, "start_time": "13:00"}
    assert "Fixed" in rig.say("gym at 1 pm for 1h", [gym])
    modelling = {**MODELLING, "start_time": "11:00"}
    out = rig.say("3d modelling practice at 11 for 4h", [modelling], answers=[0])
    assert rig.asker.asked[-1][1] == [
        "Keep Gym fixed, make 3d modelling practice pre-emptive",
        "Keep 3d modelling practice fixed, make Gym pre-emptive",
        "Cancel Gym that day",
        "Don't add it",
    ]
    assert "Pre-emptive" in out
    assert "1:00 PM - 2:00 PM" in out
    assert "Moved Gym" not in out


def test_only_the_user_can_make_a_task_unsplittable(rig):
    film = {"title": "film", "duration_minutes": 150}
    assert "Pre-emptive" in rig.say("film 2h30", [film], splittable=False)
    out = rig.say("film 2h30 in one go", [{**film, "unbreakable": True}])
    assert "Can move, but not split" in out


EXERCISE = {"title": "exercise", "duration_minutes": 60, "start_time": "13:30"}


def test_a_movable_task_gets_its_time_until_something_fixed_needs_it(rig):
    out = rig.say("exercise at 1:30 pm but keep it as movable", [EXERCISE])
    assert "1:30 PM - 2:40 PM" in out
    assert "Pre-emptive" in out
    rig.say(
        "model 6h high priority", [{"title": "model", "duration_minutes": 360, "priority": "high"}]
    )
    state = rig.store.load()
    exercise = next(t for t in state.tasks.values() if t.title == "Exercise")
    assert [f"{b.start:%H:%M}" for b in state.blocks_of(exercise.id)] == ["13:30"]
    rig.say("call at 2", [{"title": "call", "duration_minutes": 30, "start_time": "14:00"}])
    assert not rig.asker.asked
    state = rig.store.load()
    assert [f"{b.start:%H:%M}" for b in state.blocks_of(exercise.id)] == ["14:45"]


def test_a_movable_task_on_a_named_day_keeps_its_time_among_equals(rig):
    day = {"date": "2026-12-29"}
    rig.say(
        "model tomorrow 6h",
        [{"title": "model", "duration_minutes": 360, "priority": "high", **day}],
    )
    out = rig.say("exercise at 1:30 pm tomorrow but movable", [{**EXERCISE, **day}])
    assert "Tomorrow, Tue 29 Dec, 1:30 PM - 2:40 PM" in out


def test_a_fixed_task_can_be_made_movable_later(rig):
    rig.say("exercise at 1:30", [EXERCISE])
    out = rig.say(
        "make exercise movable",
        [{"title": None, "movable": None}],
        intent="change",
        entry="Exercise",
    )
    assert "Pre-emptive" in out
    assert "1:30 PM - 2:40 PM" in out


@pytest.mark.parametrize(
    "sentence, movable",
    [
        ("gym at 7, exercise at 1:30 but movable", [None, True]),
        ("gym at 7 but it can be moved, exercise at 1:30", [True, None]),
        ("gym at 7, exercise at 1:30, not movable", [None, None]),
        ("gym at 7, exercise at 1:30, can't be moved", [None, None]),
        ("gym at 7 and exercise at 1:30", [None, None]),
    ],
)
def test_movable_is_about_the_task_before_it(sentence, movable):
    items = heed_movable([Item(title="Gym"), Item(title="Exercise")], sentence)
    assert [i.movable for i in items] == movable
