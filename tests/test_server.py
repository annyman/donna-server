"""The server from outside: HTTP requests in, JSON out, with stand-ins for the models."""

import asyncio
import subprocess
from datetime import datetime, timedelta

import httpx
import pytest
from starlette.testclient import TestClient
from test_app import CREDENTIALS, Rig

from donna.config import Settings
from donna.server import main as server_main
from donna.server.desk import Desk
from donna.server.site import SiteError, fetch
from donna.server.web import Changes, create_app
from donna.store import Store


class Client:
    def __init__(self, path):
        self.rig = Rig()
        self.heard = httpx.Response(200, json={"text": " Gym at six. "})
        self.sounds = []
        self.path = path
        self.desk = Desk(
            path,
            clock=lambda: self.rig.now,
            settings=Settings,
            credentials=lambda: CREDENTIALS,
            ollama=httpx.Client(transport=httpx.MockTransport(self.rig._ollama)),
            cloud=httpx.Client(transport=httpx.MockTransport(self._cloud)),
        )
        app = create_app(self.desk, {"pc.tail.ts.net"})
        self.http = TestClient(app, base_url="http://localhost:4747")

    def _cloud(self, request):
        if request.url.path.endswith("/audio/transcriptions"):
            self.sounds.append(request)
            return self.heard
        return self.rig._cloud(request)

    def post(self, path, body, status=200):
        reply = self.http.post(f"/api/{path}", json=body)
        assert reply.status_code == status, reply.text
        return reply.json()

    def do(self, action, status="done", **values):
        reply = self.post("do", {"action": action, **values})
        assert reply["status"] == status, reply
        return reply

    def answer(self, reply, value, status="done"):
        reply = self.post("answer", {"id": reply["question"]["id"], "answer": value})
        assert reply["status"] == status, reply
        return reply

    def add(self, title, minutes=60, status="done", **values):
        reply = self.do("add", status, tasks=[{"title": title, "minutes": minutes, **values}])
        return reply["tasks"][0] if status == "done" else reply

    def plan(self, **query):
        return self.http.get("/api/plan", params=query).json()

    def times(self, day=0, **query):
        found = self.plan(days=day + 1, **query)["days"][day]["blocks"]
        return [f"{b['task']['title']} {b['start'][11:]}-{b['end'][11:]}" for b in found]


@pytest.fixture
def client(tmp_path):
    return Client(tmp_path / "donna.db")


# By form


def test_adding_with_a_form_uses_no_model(client):
    client.rig.clef = client.rig.cloud_status = None
    reply = client.do(
        "add",
        tasks=[
            {"title": "Gym", "minutes": 60, "fixed": True, "time": "13:00"},
            {"title": "Read", "minutes": 60, "load": 1, "priority": 3},
        ],
    )
    assert reply["changed"]
    assert len(reply["tasks"]) == 2
    assert client.times() == ["Read 09:00-10:10", "Gym 13:00-14:00"]
    task = client.plan()["days"][0]["blocks"][0]["task"]
    assert (task["load"], task["priority"], task["fixed"], task["guesses"]) == (1, 3, False, [])
    client.do("undo")  # both were one change
    assert client.times() == []


def test_a_time_on_a_pre_emptive_task_is_only_a_wish(client):
    client.add("Read", time="13:00")
    assert client.times() == ["Read 13:00-14:10"]
    client.add("Call", 30, fixed=True, time="13:30")
    assert client.times() == ["Call 13:30-14:00", "Read 14:15-15:25"]


def test_every_option_survives_the_trip(client):
    form = {
        "title": "Physics",
        "kind": "task",
        "minutes": 180,
        "fixed": False,
        "date": "2026-12-29",
        "time": "14:00",
        "after": "13:00",
        "before": "20:00",
        "priority": 3,
        "load": 1,
        "split": True,
        "max_part": 60,
        "deadline_date": "2026-12-30",
        "deadline_time": "18:00",
        "repeat": [],
        "repeat_until": None,
        "guesses": ["load"],
    }
    task_id = client.do("add", tasks=[form])["tasks"][0]
    task = client.http.get(f"/api/tasks/{task_id}").json()
    assert {name: task[name] for name in form} == form


def test_a_repeat_and_a_reminder(client):
    client.add("Gym", fixed=True, time="18:00", repeat=[0, 2], repeat_until="2027-01-06")
    client.do("add", tasks=[{"title": "Call mum", "kind": "reminder", "time": "17:00"}])
    days = client.plan(days=10)["days"]
    assert [d["date"][8:] for d in days if d["blocks"]] == ["28", "30", "04", "06"]
    assert [r["title"] for r in days[0]["reminders"]] == ["Call mum"]


@pytest.mark.parametrize(
    "form",
    [
        {},
        {"title": " "},
        {"title": "x", "minutes": "60"},
        {"title": "x", "minutes": True},
        {"title": "x", "minutes": 60, "fixed": True},
        {"title": "x", "minutes": 60, "time": "25:00"},
        {"title": "x", "minutes": 60, "time": "10:00+02:00"},
        {"title": "x", "minutes": 60, "repeat": [7]},
        {"title": "x", "minutes": 60, "colour": "red"},
        {"title": "x", "kind": "reminder"},
        "x",
    ],
)
def test_nonsense_forms_are_refused(client, form):
    assert "error" in client.post("do", {"action": "add", "tasks": [form]}, 400)
    assert client.times() == []


@pytest.mark.parametrize("body", [[], {}, {"action": "explode"}, {"action": "_load"}])
def test_nonsense_actions_are_refused(client, body):
    client.post("do", body, 400)


# Questions


def test_a_clash_is_put_to_the_user(client):
    client.add("Gym", fixed=True, time="13:00")
    reply = client.add("Meeting", 30, "question", fixed=True, time="13:30")
    assert reply["question"]["text"] == "Meeting overlaps Gym."
    assert len(reply["question"]["options"]) == 4
    assert client.times() == ["Gym 13:00-14:00"]
    client.answer(reply, 1)
    assert client.times() == ["Meeting 13:30-14:00", "Gym 14:15-15:25"]


def test_no_answer_changes_nothing(client):
    client.add("Gym", fixed=True, time="13:00")
    reply = client.add("Meeting", 30, "question", fixed=True, time="13:30")
    assert not client.answer(reply, None)["changed"]
    assert client.times() == ["Gym 13:00-14:00"]


def test_a_question_can_be_answered_once(client):
    reply = client.add("Read", None, "question")
    assert reply["question"]["options"] is None
    for wrong in (3, True, ["1h"]):
        client.post("answer", {"id": reply["question"]["id"], "answer": wrong}, 400)
    client.answer(reply, "1h")
    client.answer(reply, "1h", "failed")
    assert client.times() == ["Read 09:00-10:10"]


def test_models_are_not_asked_again_after_an_answer(client):
    client.rig.items = [{"title": "read"}]
    reply = client.do("say", "question", sentence="read a book")
    asked = len(client.rig.cloud_requests), len(client.rig.clef_requests)
    client.answer(reply, "45 min")
    assert (len(client.rig.cloud_requests), len(client.rig.clef_requests)) == asked
    assert client.times() == ["Read 09:00-09:55"]


def test_a_stale_answer_is_not_used_for_another_question(client):
    gym = client.add("Gym", fixed=True, time="13:00")
    reply = client.add("Meeting", 30, "question", fixed=True, time="13:30")
    client.do("cancel", id=gym)
    client.add("Dentist", fixed=True, time="13:15")
    reply = client.answer(reply, 1, "question")
    assert "Dentist" in reply["question"]["text"]


# In words


def test_a_sentence(client):
    client.rig.items = [{"title": "read", "duration_minutes": 60}]
    reply = client.do("say", sentence="read for an hour")
    assert reply["changed"]
    assert any(m["text"].startswith("Added Read: Today") for m in reply["messages"])
    assert not any("[" in m["text"] or "undo" in m["text"] for m in reply["messages"])
    assert reply["days"][0]["blocks"][0]["task"]["title"] == "Read"
    assert client.plan()["undo"] == "read for an hour"


def test_looking_at_other_days_changes_nothing(client):
    reply = client.do("say", sentence="next week")
    assert len(reply["days"]) == 7
    assert not reply["changed"]


def test_reading_shows_the_tasks_without_adding_them(client):
    client.rig.items = [
        {"title": "gym", "duration_minutes": 60, "start_time": "18:00"},
        {"title": "read", "after_time": "13:00"},
    ]
    client.rig.clef = {"intent": "add", "demand": (2, 0.4)}
    reply = client.do("read", sentence="gym at 6 for 1h and read after 1")
    gym, read = reply["understood"]
    assert (gym["title"], gym["fixed"], gym["time"], gym["guesses"]) == (
        "Gym",
        True,
        "18:00",
        ["load"],
    )
    assert (read["minutes"], read["after"], read["fixed"]) == (None, "13:00", False)
    assert client.times() == []
    read["minutes"] = 30
    client.do("add", tasks=[gym, read], sentence="gym at 6 for 1h and read after 1")
    assert client.times() == ["Read 13:00-13:35", "Gym 18:00-19:00"]
    blocks = client.plan()["days"][0]["blocks"]
    assert blocks[1]["task"]["guesses"] == ["load"]


def test_reading_acts_on_anything_else(client):
    client.add("Read")
    reply = client.do("read", sentence="having lunch now, 40 min")
    assert reply["changed"]
    assert client.times() == ["Lunch 09:00-09:40", "Read 09:40-10:50"]


def test_a_sentence_waits_for_the_models(client):
    client.rig.clef = None
    client.do("say", "failed", sentence="read for an hour")
    (waiting,) = client.plan()["waiting"]
    assert waiting["sentence"] == "read for an hour"
    client.do("waiting", "failed", id=waiting["id"])
    assert client.plan()["waiting"]
    client.rig.clef = {"intent": "add"}
    client.rig.now += timedelta(hours=5)
    client.rig.items = [{"title": "read", "duration_minutes": 60, "date": "2026-12-29"}]
    client.do("waiting", id=waiting["id"])
    assert not client.plan()["waiting"]
    assert client.times(1) == ["Read 09:00-10:10"]


def test_a_sentence_saved_twice_is_added_once(client):
    client.rig.items = [{"title": "read", "duration_minutes": 60}]
    store = Store(client.path)
    store.add_to_inbox("read", client.rig.now)
    store.add_to_inbox("Read", client.rig.now)
    client.do("waiting", id=client.plan()["waiting"][0]["id"])
    assert not client.plan()["waiting"]
    assert client.times() == ["Read 09:00-10:10"]


# Stopping, and what went on inside


def test_a_change_can_be_stopped_before_it_is_saved(client, monkeypatch):
    understand = client.desk._actions

    def slow(*args):
        assert client.post("stop", {"request": "a"}) == {"stopped": True}
        return understand(*args)

    monkeypatch.setattr(client.desk, "_actions", slow)
    reply = client.do("add", "failed", tasks=[{"title": "Read", "minutes": 60}], request="a")
    assert reply["messages"] == [{"text": "Stopped. Nothing was changed.", "detail": False}]
    monkeypatch.undo()
    assert client.times() == []


def test_stopping_can_come_first_or_too_late(client):
    form = {"title": "Read", "minutes": 60}
    assert client.post("stop", {"request": "a"})["stopped"]
    client.do("add", "failed", tasks=[form], request="a")
    client.do("add", tasks=[form], request="b")
    assert not client.post("stop", {"request": "b"})["stopped"]
    assert client.times() == ["Read 09:00-10:10"]
    client.do("undo", request="c")
    assert not client.post("stop", {"request": "c"})["stopped"]


def test_a_stopped_sentence_is_not_saved_for_later(client):
    client.rig.clef = None
    client.post("stop", {"request": "a"})
    client.do("say", "failed", sentence="read for an hour", request="a")
    assert not client.plan()["waiting"]


def test_the_steps_are_sent_when_asked_for(client):
    client.rig.items = [{"title": "read", "duration_minutes": 60}]
    server_main.logging.getLogger("donna").setLevel("DEBUG")
    log = "\n".join(client.do("say", sentence="read for an hour", dev=True)["log"])
    assert "intent add" in log
    assert "Bearer" not in log
    assert "log" not in client.do("say", sentence="today")


def test_a_bug_is_reported_as_a_failure(client, monkeypatch):
    monkeypatch.setattr(client.desk, "_actions", lambda *_: 1 / 0)
    (message,) = client.do("say", "failed", sentence="today")["messages"]
    assert "ZeroDivisionError" in message["text"]


def test_the_reply_says_when_other_tasks_moved(client):
    assert not client.do("add", tasks=[{"title": "Read", "minutes": 60}])["others_moved"]
    gym = {"title": "Gym", "minutes": 60, "fixed": True, "time": "09:00"}
    assert client.do("add", tasks=[gym])["others_moved"]


def test_listing_every_task(client):
    client.add("Dentist", 30, fixed=True, date="2027-03-01", time="10:00")
    client.add("Read")
    client.add("Old")
    client.do("cancel", id=client.add("Gone"))
    client.do("add", tasks=[{"title": "Call mum", "kind": "reminder", "time": "17:00"}])
    client.rig.now += timedelta(hours=1, minutes=30)
    found = client.http.get("/api/tasks").json()["tasks"]
    assert [t["title"] for t in found] == ["Read", "Old", "Call mum", "Dentist"]
    assert found[0]["status"] == "done"
    assert found[3]["start"] == "2027-03-01T10:00"
    client.rig.now += timedelta(days=2)
    found = client.http.get("/api/tasks").json()["tasks"]
    assert "Read" not in [t["title"] for t in found]


# Editing


def test_editing_changes_only_what_is_sent(client):
    task = client.add("Read", time="13:00", load=3)
    client.do("edit", id=task, set={"title": "Read more", "priority": 3})
    found = client.http.get(f"/api/tasks/{task}").json()
    assert (found["title"], found["priority"], found["load"]) == ("Read more", 3, 3)
    assert client.times() == ["Read more 13:00-14:10"]
    client.do("edit", id=task, set={"minutes": 30})
    assert client.times() == ["Read more 13:00-13:35"]


def test_null_takes_a_value_away(client):
    task = client.add("Read", after="15:00", deadline_date="2026-12-29", max_part=40)
    assert client.times() == ["Read 15:00-15:35", "Read 15:50-16:25"]
    client.do(
        "edit",
        id=task,
        set={"after": None, "deadline_date": None, "deadline_time": None, "max_part": None},
    )
    found = client.http.get(f"/api/tasks/{task}").json()
    assert (found["after"], found["deadline_date"], found["max_part"]) == (None, None, None)
    assert client.times() == ["Read 09:00-10:10"]


def test_a_task_with_its_time_in_the_past_can_still_be_renamed(client):
    task = client.add("Read", time="09:00")
    client.rig.now += timedelta(minutes=30)
    client.do("edit", id=task, set={"title": "Study"})
    assert client.times() == ["Study 09:00-10:10"]
    reply = client.do("edit", "failed", id=task, set={"time": "15:00"})
    assert "already started" in reply["messages"][0]["text"]
    client.do("edit", id=task, set={"minutes": 90})
    assert client.times() == ["Study 09:00-10:50"]


def test_editing_a_repeat(client):
    task = client.add("Gym", fixed=True, time="18:00", repeat=[0, 1, 2, 3, 4, 5, 6])
    client.do("edit", id=task, set={"time": "19:00"})
    assert client.times() == ["Gym 19:00-20:00"]
    assert client.times(1) == ["Gym 18:00-19:00"]
    client.do("edit", id=task + 1, every=True, set={"time": "07:00", "minutes": 30})
    assert client.times(1) == client.times(5) == ["Gym 07:00-07:30"]
    client.do(
        "edit",
        id=client.plan(days=2)["days"][1]["blocks"][0]["task"]["id"],
        every=True,
        set={"title": "Swim"},
    )
    assert client.times(3) == ["Swim 07:00-07:30"]
    client.do("edit", "failed", id=task, every=True, set={"repeat": []})


def test_a_task_can_start_to_repeat(client):
    task = client.add("Gym", fixed=True, time="18:00")
    client.do("edit", id=task, set={"repeat": [0, 1, 2, 3, 4, 5, 6]})
    assert client.times() == client.times(3) == ["Gym 18:00-19:00"]
    client.do("undo")
    assert client.times(3) == []


# By button


def test_dragging(client):
    gym = client.add("Gym", fixed=True, time="13:00")
    read = client.add("Read")
    client.do("move", id=gym, to="2026-12-28T15:00")
    client.do("move", id=read, to="2026-12-28T11:00")
    assert client.times() == ["Read 11:00-12:10", "Gym 15:00-16:00"]
    fixed = {b["task"]["title"]: b["task"]["fixed"] for b in client.plan()["days"][0]["blocks"]}
    assert fixed == {"Gym": True, "Read": False}
    client.do("move", "failed", id=gym, to="2026-12-28T08:00")


def test_the_rest_of_a_half_done_task_can_be_dragged(client):
    task = client.add("Model", 240)
    client.rig.now += timedelta(hours=2, minutes=30)
    client.do("move", id=task, to="2026-12-28T17:00")
    assert client.times()[0].startswith("Model 09:00")
    assert client.times()[-1].startswith("Model 17:00")


def test_the_pin(client):
    task = client.add("Read")
    client.rig.now -= timedelta(hours=1)
    client.do("pin", id=task)
    assert client.plan()["days"][0]["blocks"][0]["task"]["fixed"]
    client.do("pin", "failed", id=task)
    client.do("unpin", id=task)
    assert not client.plan()["days"][0]["blocks"][0]["task"]["fixed"]
    client.do("unpin", "failed", id=task)


def test_the_now_card(client):
    task = client.add("Read", 60)
    client.add("Gym", 30)
    client.rig.now += timedelta(minutes=30)
    now = client.http.get("/api/now").json()
    assert now["current"]["task"]["title"] == "Read"
    assert now["current"]["minutes_left"] == 40
    assert now["next"]["task"]["title"] == "Gym"
    client.do("more", id=task, minutes=10)
    assert client.times()[0] == "Read 09:00-10:25"
    client.do("break")
    assert client.http.get("/api/now").json()["current"]["task"]["open"]
    client.rig.now += timedelta(minutes=20)
    client.do("back")
    assert client.http.get("/api/now").json()["current"]["task"]["title"] == "Read"
    client.do("done", id=task)
    assert client.http.get(f"/api/tasks/{task}").json()["status"] == "done"
    client.do("done", "failed", id=999)


def test_not_done(client):
    task = client.add("Read", 60)
    client.rig.now += timedelta(hours=2)
    client.do("missed", id=task)
    assert client.times() == ["Read 11:00-12:10"]
    client.rig.now += timedelta(hours=2)
    client.do("missed", id=task, minutes_left=20)
    assert client.times()[-1] == "Read 13:00-13:20"


def test_cancelling_every_repeat(client):
    task = client.add("Gym", fixed=True, time="18:00", repeat=[0, 1, 2, 3, 4, 5, 6])
    client.do("cancel", id=task)
    assert client.times() == [] and client.times(1)
    client.do("cancel", id=task + 1, every=True)
    assert client.times(1) == []


# Trying things out


def test_a_preview_saves_nothing(client):
    client.add("Read", 60)
    before = Store(client.path).load()
    form = {"title": "Essay", "minutes": 60, "priority": 3}
    reply = client.post("preview", {"change": {"action": "add", "tasks": [form]}})
    assert [b["start"][11:] for b in reply["landed"]] == ["10:25"]  # Read starts now, so it stays
    assert reply["status"] == "done"
    assert len(reply["days"][0]["blocks"]) == 2
    assert Store(client.path).load() == before
    assert client.times() == ["Read 09:00-10:10"]


def test_a_preview_says_what_moves(client):
    client.add("Read", 60)
    client.rig.now -= timedelta(hours=2)
    form = {"title": "Class", "minutes": 60, "fixed": True, "time": "09:00"}
    reply = client.post("preview", {"change": {"action": "add", "tasks": [form]}})
    assert [m["title"] for m in reply["moved"]] == ["Read"]


def test_a_preview_shows_the_question(client):
    client.add("Gym", fixed=True, time="13:00")
    form = {"title": "Meeting", "minutes": 30, "fixed": True, "time": "13:30"}
    reply = client.post("preview", {"change": {"action": "add", "tasks": [form]}})
    assert reply["question"]["text"] == "Meeting overlaps Gym."
    client.post("preview", {"change": {"action": "say", "sentence": "x"}}, 400)


# Speech


def test_speech(client):
    reply = client.http.post(
        "/api/hear", content=b"sound", headers={"content-type": "audio/webm;codecs=opus"}
    )
    assert reply.json() == {"text": "Gym at six."}
    sent = client.sounds[0].read()
    assert b"whisper-large-v3-turbo" in sent and b"speech.webm" in sent
    client.heard = httpx.Response(402, json={"error": {"message": "No credits."}})
    reply = client.http.post("/api/hear", content=b"x", headers={"content-type": "audio/webm"})
    assert reply.status_code == 502 and "No credits." in reply.json()["error"]
    reply = client.http.post("/api/hear", content=b"x", headers={"content-type": "text/plain"})
    assert reply.status_code == 400


# Who may ask


@pytest.mark.parametrize(
    "headers, status",
    [
        ({}, 200),
        ({"host": "127.0.0.1:4747"}, 200),
        ({"host": "pc.tail.ts.net"}, 200),
        ({"host": "pc.tail.ts.net", "origin": "https://pc.tail.ts.net"}, 200),
        ({"origin": "http://localhost:4747", "sec-fetch-site": "same-origin"}, 200),
        ({"host": "evil.test"}, 403),
        ({"origin": "https://evil.test"}, 403),
        ({"origin": "http://localhost:3000"}, 403),
        ({"origin": "null"}, 403),
        ({"sec-fetch-site": "cross-site", "sec-fetch-mode": "no-cors"}, 403),
    ],
)
def test_other_sites_are_turned_away(client, headers, status):
    assert client.http.get("/api/plan", headers=headers).status_code == status


def test_a_plain_form_on_another_site_cannot_post(client):
    reply = client.http.post(
        "/api/do", content='{"action":"undo"}', headers={"content-type": "text/plain"}
    )
    assert reply.status_code == 400


# Alongside the command line


def test_the_command_line_and_the_server_share_a_calendar(client):
    client.add("Read")
    store = Store(client.path)
    client.rig.donna.store = store
    client.rig.say("gym at 1", [{"title": "gym", "duration_minutes": 60, "start_time": "13:00"}])
    assert client.times() == ["Read 09:00-10:10", "Gym 13:00-14:00"]


def test_upkeep_does_not_get_in_the_way_of_a_slow_sentence(client):
    client.add("Read")
    store = Store(client.path)
    state = store.load()
    client.rig.now += timedelta(hours=3)
    client.plan()  # marks Read as done and saves that
    state.tasks[1].title = "Changed"
    store.save(state, "slow sentence")
    assert client.plan()["undo"] == "slow sentence"


def test_a_change_made_meanwhile_is_not_lost(client, monkeypatch):
    client.add("Read")
    real, raced = Store.save, []

    def save(store, state, label=None):
        if label and not raced:
            raced.append(1)
            other = Store(client.path)
            changed = other.load()
            changed.tasks[1].title = "Renamed"
            real(other, changed, "other")
        real(store, state, label)

    monkeypatch.setattr(Store, "save", save)
    client.add("Gym", fixed=True, time="13:00")
    assert client.times() == ["Renamed 09:00-10:10", "Gym 13:00-14:00"]


def test_listeners_hear_about_changes(client, monkeypatch):
    monkeypatch.setattr("donna.server.web.LOOK_EVERY", 0.01)

    async def listen():
        changes = Changes(client.path)
        watch = asyncio.create_task(changes.watch())
        stream = changes.stream()
        first = await asyncio.wait_for(anext(stream), 2)
        waiting = asyncio.create_task(anext(stream))
        await asyncio.sleep(0.05)
        assert not waiting.done()
        await asyncio.to_thread(client.add, "Gym")
        second = await asyncio.wait_for(waiting, 2)
        watch.cancel()
        return first, second

    client.add("Read")
    first, second = asyncio.run(listen())
    assert first.startswith("event: plan") and first != second


# Running in the background


class Pc:
    """A PC with systemd, where Donna may be running."""

    def __init__(self, home):
        self.home, self.ran = home, []
        self.active = self.enabled = self.terminal = self.other = False
        self.starts = True

    def run(self, words, **_):
        self.ran.append(words)
        if words[0] == "tailscale":
            return subprocess.CompletedProcess(words, 0, b'{"Self": {"DNSName": "pc.ts.net."}}')
        verb, code = words[2], 0
        if verb == "is-active":
            code = 0 if self.active else 3
        elif verb == "is-enabled":
            code = 0 if self.enabled else 1
        elif verb in ("start", "restart"):
            self.active = self.starts
        elif verb == "stop":
            self.active = False
        elif verb == "enable":
            self.enabled = True
        elif verb == "disable":
            self.active = self.enabled = False
        return subprocess.CompletedProcess(words, code, b"")


@pytest.fixture
def pc(monkeypatch, tmp_path, capsys):
    pc = Pc(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(server_main.shutil, "which", lambda _: "/opt/my tools/donna-server")
    monkeypatch.setattr(server_main.subprocess, "run", pc.run)
    monkeypatch.setattr(server_main.time, "sleep", lambda _: None)
    monkeypatch.setattr(server_main, "answers", lambda _: pc.active or pc.terminal)
    monkeypatch.setattr(server_main, "_in_use", lambda _: pc.active or pc.terminal or pc.other)
    monkeypatch.setattr(server_main, "_clef", lambda *_: "ready")
    monkeypatch.setattr(server_main, "fetch", lambda folder: folder.mkdir(parents=True))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)

    def donna_server(*words, code=0):
        monkeypatch.setattr("sys.argv", ["donna-server", *words])
        try:
            server_main.main()
            found, said = 0, ""
        except SystemExit as stopped:
            found = stopped.code if isinstance(stopped.code, int) else 1
            said = stopped.code if isinstance(stopped.code, str) else ""
        assert found == code
        shown = capsys.readouterr()
        return shown.out + shown.err + said

    pc.do = donna_server
    return pc


def test_installing(pc):
    out = pc.do("install")
    unit = server_main.unit_path().read_text()
    assert 'ExecStart="/opt/my tools/donna-server"' in unit
    assert pc.active and pc.enabled and "https://pc.ts.net" in out
    pc.do("uninstall")
    assert not server_main.unit_path().exists()


def test_starting_and_stopping(pc):
    for word in ("start", "restart", "uninstall"):
        assert "donna-server install" in pc.do(word, code=1)
    assert "wasn't running" in pc.do("stop")
    pc.do("install")
    assert "already running" in pc.do("start")
    assert "Donna stopped" in pc.do("stop")
    assert not pc.active and pc.enabled
    assert "running at" in pc.do("start") and pc.active
    assert "again" in pc.do("restart") and pc.active


def test_a_start_that_fails_is_reported(pc):
    pc.do("install")
    pc.do("stop")
    pc.starts = False
    assert "donna-server logs" in pc.do("start", code=1)


def test_a_taken_port_is_explained(pc):
    pc.do("install")
    assert "donna-server stop" in pc.do(code=1)
    pc.do("stop")
    pc.terminal = True
    for words in ((), ("start",), ("restart",), ("install",), ("stop",)):
        assert "Ctrl-C there" in pc.do(*words, code=1)
    pc.terminal, pc.other = False, True
    for words in ((), ("start",)):
        assert "Another program" in pc.do(*words, code=1)


def test_the_status(pc):
    out = pc.do("status", code=1)
    assert "not running" in out and "donna-server install" in out
    pc.do("install")
    out = pc.do("status")
    assert "running in the background" in out and "At login     yes" in out
    pc.do("stop")
    pc.terminal = True
    assert "from a terminal" in pc.do("status")


def test_the_logs(pc):
    pc.do("logs", "-f")
    assert pc.ran[-1][0] == "journalctl" and pc.ran[-1][-1] == "-f"
    pc.do("logs")
    assert "-f" not in pc.ran[-1]


def test_unknown_words_and_ports(pc):
    assert "status" in pc.do("--help")
    assert "I don't know: strat" in pc.do("strat", code=2)
    assert "needs a number" in pc.do("--port", "80", code=1)


def test_whether_clef_is_ready(monkeypatch):
    def llama(file, *writes):
        architecture = {"output_modalities": list(writes)}
        return {"id": f"/models/{file}", "owned_by": "llamacpp", "architecture": architecture}

    servers = {
        "http://ollama": [{"id": "clef-flash:latest", "owned_by": "library"}],
        "http://empty": None,  # as Ollama says it
        "http://llama": [llama("clef-flash-Q4_K_M.gguf", "decisions")],
        "http://chat": [llama("qwen.gguf", "text")],
    }

    def models(url, **_):
        request = httpx.Request("GET", url)
        if "off" in url:
            raise httpx.ConnectError("off")
        if "loading" in url:
            return httpx.Response(503, json={"error": {}}, request=request)
        data = servers[url.removesuffix("/v1/models")]
        return httpx.Response(200, json={"object": "list", "data": data}, request=request)

    monkeypatch.setattr(server_main.httpx, "get", models)

    def clef(where, model="clef-flash"):
        return server_main._clef(f"http://{where}", model)

    assert clef("ollama") == "ready"
    assert "ollama pull other" in clef("ollama", "other")
    assert "ollama pull clef-flash" in clef("empty")
    assert clef("llama") == "ready, in llama-server"
    assert "llama-server runs qwen.gguf" in clef("chat")
    assert clef("loading") == "still loading"
    assert "can't reach it at http://off" in clef("off")


def test_the_clock_is_the_users(client):
    assert client.plan()["now"] == datetime.isoformat(client.rig.now, timespec="minutes")


# Typed by hand


def form(client, status=200, **body):
    return client.post("form", body, status)


def texts(reply):
    return {line["name"]: line["text"] for line in reply["lines"] if line["text"]}


def test_a_form_is_filled_in_line_by_line(client):
    reply = form(client)
    assert reply["missing"] == {"name": "title", "text": "What is it?"}
    reply = form(client, form=reply["form"], fields={"title": "Physics"})
    assert reply["missing"]["name"] == "length" and reply["summary"] == []
    typed = {
        "length": "3h",
        "time": "2pm",
        "after": "1pm",
        "before": "20:00",
        "priority": "high",
        "load": "l",
        "parts": "1h",
        "deadline": "wed 6pm",
        "day": "tomorrow",
    }
    reply = form(client, form=reply["form"], fields=typed)
    assert reply["missing"] is None and reply["problems"] == {}
    assert texts(reply) == {
        "title": "Physics",
        "type": "Pre-emptive",
        "length": "3h",
        "day": "Tomorrow, Tue 29 Dec",
        "time": "2:00 PM",
        "after": "1:00 PM",
        "before": "8:00 PM",
        "priority": "High",
        "load": "Low",
        "parts": "Can be split, at most 1h at a time",
        "deadline": "Wednesday 30 Dec, 6:00 PM",
    }
    assert reply["summary"][0].startswith("Goes to Tomorrow, Tue 29 Dec, 2:00 PM")
    assert client.plan()["undo"] is None  # nothing was saved
    client.do("add", tasks=[reply["form"]])


def test_lines_that_cannot_be_read_leave_the_form_alone(client):
    reply = form(client, fields={"title": "Read", "length": "ages", "time": "6"})
    assert set(reply["problems"]) == {"length", "time"}
    assert reply["form"]["title"] == "Read" and reply["form"]["minutes"] is None
    form(client, 400, fields={"colour": "red"})
    form(client, 400, fields={"title": 3})
    form(client, 400, id=99)


def test_a_form_can_be_an_existing_task(client):
    task_id = client.add("Read")
    reply = form(client, id=task_id)
    assert reply["form"]["title"] == "Read" and reply["summary"] == []
    reply = form(client, id=task_id, form=reply["form"], fields={"length": "2h"})
    assert reply["summary"] == ["Goes to Today, Mon 28 Dec, 9:00 AM - 11:25 AM"]
    client.do("edit", id=task_id, set=reply["form"])
    assert client.times() == ["Read 09:00-11:25"]


def test_a_whole_form_keeps_the_other_guesses(client):
    client.rig.clef = {"intent": "add", "priority": (2, 0.3), "demand": (2, 0.3)}
    client.rig.items = [{"title": "read", "duration_minutes": 60}]
    (task_id,) = client.do("say", sentence="read for an hour")["tasks"]
    guesses = client.http.get(f"/api/tasks/{task_id}").json()["guesses"]
    assert guesses
    edited = form(client, id=task_id, fields={"length": "2h"})["form"]
    client.do("edit", id=task_id, set=edited)
    assert client.http.get(f"/api/tasks/{task_id}").json()["guesses"] == guesses
    client.do("edit", id=task_id, set={g: 2 for g in guesses})
    assert client.http.get(f"/api/tasks/{task_id}").json()["guesses"] == []


def test_a_reminder_in_a_form(client):
    reply = form(client, fields={"title": "Call mum", "type": "reminder"})
    assert reply["missing"]["name"] == "time"
    reply = form(client, form=reply["form"], fields={"time": "5pm"})
    assert reply["summary"] == ["Goes to Today, Mon 28 Dec, 5:00 PM"]


def test_adding_and_editing_with_typed_lines(client):
    client.do("add", fields={"title": "Gym", "length": "1h", "at": "6pm"})
    assert client.times() == ["Gym 18:00-19:00"]
    client.do("edit", task="gym", fields={"length": "30m"})
    assert client.times() == ["Gym 18:00-18:30"]
    reply = client.do("edit", task="gym", fields={"length": "30m"})
    assert reply["messages"][0]["text"] == "That's how it is already." and not reply["changed"]
    for fields in ({"length": "1h"}, {"title": "x", "at": "6"}, {"title": "x", "type": "fixed"}):
        client.do("add", "failed", fields=fields)
    client.do("add", "failed", fields={"title": "x", "length": "1h", "at": "6pm", "around": "7pm"})
    reply = client.do("add", "question", fields={"title": "Draw"})
    client.answer(reply, "45 min")
    assert client.times() == ["Draw 09:00-09:55", "Gym 18:00-18:30"]


def test_changing_tasks_with_a_phrase(client):
    task_id = client.add("Read")
    client.do("move", phrase="read 3pm")
    assert client.times() == ["Read 15:00-16:10"]
    client.do("move", phrase="read to tomorrow")
    assert client.times(1) == ["Read 15:00-16:10"]
    client.do("move", phrase=f"{task_id} wed 7pm")
    assert client.times(2) == ["Read 19:00-20:10"]
    client.do("more", phrase="read 30m")
    client.do("more", phrase="30m read")
    assert client.plan(days=3)["days"][2]["blocks"][0]["task"]["minutes"] == 120
    client.do("break", phrase="tea 20m")
    assert client.times() == ["tea 09:00-09:20"]
    client.do("undo")
    client.do("break", phrase="15m")
    assert client.times() == ["Break 09:00-09:15"]


def test_moving_to_a_day_keeps_a_task_without_a_time_free(client):
    client.add("Read")
    client.do("move", phrase="read tomorrow")
    task = client.plan(days=2)["days"][1]["blocks"][0]["task"]
    assert task["time"] is None and task["date"] == "2026-12-29"
    client.do("move", phrase="read 12am")
    assert client.http.get("/api/tasks").json()["tasks"][0]["time"] == "00:00"


def test_what_is_not_clear_is_read_as_a_sentence(client):
    client.add("Read")
    client.do("move", "failed", phrase="read to 7")
    client.do("done", "failed", task="reading my mail")
    client.rig.clef = {"intent": "view", "view": "today"}
    reply = client.do("move", phrase="read to 7", otherwise="move read to 7")
    assert reply["days"] and not reply["changed"]
    assert client.do("show", task="me today", otherwise="show me today")["days"]
    # An id that isn't there is a mistake, not a sentence.
    client.do("done", "failed", task="99", otherwise="done 99")


def test_the_current_task_needs_no_name(client):
    client.do("done", "failed", task="")
    client.add("Read", split=False)
    client.rig.now += timedelta(minutes=30)
    client.do("missed", task="", left="45m")
    client.do("done", task="")
    client.do("done", "failed", task="")


def test_two_tasks_with_one_name(client):
    for at in ("13:00", "15:00"):
        client.add("Call", 30, fixed=True, time=at)
    reply = client.do("cancel", "question", task="call")
    assert reply["question"]["options"][1] == "Call (Today, Mon 28 Dec, 3:00 PM)"
    client.answer(reply, 1)
    assert client.times() == ["Call 13:00-13:30"]
    client.add("Call", 30, fixed=True, time="15:00")
    client.answer(client.do("cancel", "question", task="call"), None, "failed")


def test_a_routine_is_listed_and_meant_once(client):
    client.add("Gym", fixed=True, time="18:00", repeat=[0, 1, 2, 3, 4, 5, 6])
    (task,) = client.http.get("/api/tasks").json()["tasks"]
    assert task["repeats"] == "every day" and task["start"] == "2026-12-28T18:00"
    assert len(client.http.get("/api/tasks?every=1").json()["tasks"]) > 20
    client.do("cancel", task="gym")
    assert client.times() == [] and client.times(1) == ["Gym 18:00-19:00"]


def test_showing_days_and_tasks(client):
    client.add("Read", date="2027-01-01")
    assert [d["date"] for d in client.do("plan", day="fri")["days"]] == ["2027-01-01"]
    days = client.do("plan", week=True)["days"]
    assert len(days) == 7 and days[0]["date"] == "2026-12-28"
    client.do("plan", "failed", day="my day")
    task = client.do("show", task="read")["task"]
    assert texts(task)["day"] == "Friday 1 Jan" and len(task["times"]) == 1


def test_free_time_and_rounds_come_with_the_day(client):
    client.add("Read", 50)
    client.rig.now += timedelta(minutes=2)
    (day,) = client.plan()["days"]
    assert day["free"] == [["2026-12-28T10:00", "2026-12-28T21:00"]]
    assert day["blocks"][0]["rounds"] == [20, 20, 10]
    assert client.plan(**{"from": "2026-12-27"})["days"][0]["free"] == []


def test_saved_sentences_follow_one_by_one(client):
    client.rig.clef = None
    for sentence in ("read for an hour", "draw for an hour"):
        client.do("say", "failed", sentence=sentence)
    reply = client.do("say", sentence="today")
    assert reply["next"] == {"action": "waiting", "id": 1}
    reply = client.do(status="failed", **reply["next"])
    assert reply["next"] is None
    said = [message["text"] for message in reply["messages"]]
    assert said[0] == "Saved Mon 9:00 AM: read for an hour"
    assert said[-1] == "2 saved sentences still waiting."
    client.rig.clef = {"intent": "add"}
    client.rig.items = [{"title": "read", "duration_minutes": 60}]
    reply = client.do("waiting")
    assert reply["next"] == {"action": "waiting", "id": 2}
    assert client.do(**reply["next"])["next"] is None
    client.do("waiting", "failed")
    client.do("forget", "failed", id=2)


def test_nothing_is_said_twice_when_a_question_is_answered(client):
    client.rig.clef = {"intent": ("add", 0.4)}
    client.rig.items = [{"title": "draw"}]
    reply = client.do("say", "question", sentence="draw")
    assert "I took that as: add?" in [m["text"] for m in reply["messages"]]
    reply = client.answer(reply, "1h")
    assert "I took that as: add?" not in [m["text"] for m in reply["messages"]]


# For the web UI


def test_progress_through_the_rounds(client):
    client.add("Read", 50)

    def progress(minutes):
        client.rig.now = client.rig.now.replace(minute=minutes)
        return client.http.get("/api/now").json()["current"]["progress"]

    found = progress(10)
    assert (found["round"], found["rounds"], found["rest_left"]) == (1, 3, 0)
    assert found["sizes"] == [20, 20, 10] and found["done"] == [10, 0, 0]
    assert progress(22)["rest_left"] == 3 and progress(22)["done"] == [20, 0, 0]
    assert progress(30)["round"] == 2 and progress(30)["done"] == [20, 5, 0]
    assert progress(59)["done"] == [20, 20, 9]


def test_progress_without_rounds(client):
    client.add("Gym", fixed=True, time="09:00")
    client.rig.now += timedelta(minutes=15)
    found = client.http.get("/api/now").json()
    assert found["current"]["progress"]["done"] == [15]
    client.add("Read", fixed=True, time="12:00")
    assert client.http.get("/api/now").json()["next"]["minutes_until"] == 165


def test_a_form_shows_the_plan_with_other_new_tasks(client):
    client.add("Read")
    gym = {"title": "Gym", "minutes": 60, "fixed": True, "time": "09:00"}
    reply = form(client, also=[gym], days=1)
    assert reply["missing"] and reply["status"] is None
    (day,) = reply["plan"]["days"]
    seen = [(b["task"]["title"], b["new"], b["moved"], b["was"]) for b in day["blocks"]]
    assert seen == [("Gym", True, False, None), ("Read", False, True, "2026-12-28T09:00")]
    typed = {"title": "Draw", "length": "30m"}
    reply = form(client, also=[gym], days=1, fields=typed)
    assert reply["status"] == "done" and len(reply["plan"]["days"][0]["blocks"]) == 3
    assert day["work"] == 120
    reply = form(client, fields={"title": "Class", "length": "1h", "at": "9am"})
    assert reply["status"] == "done" and reply["plan"] is None
    assert client.times() == ["Read 09:00-10:10"]


def test_dragging_the_end_of_a_task(client):
    read = client.add("Read")
    client.do("resize", id=read, to="2026-12-28T10:50")  # 5 rounds with 4 breaks end at 10:55
    assert client.times() == ["Read 09:00-10:50"]
    client.do("resize", id=read, to="2026-12-28T08:00")
    assert client.times() == ["Read 09:00-09:05"]
    gym = client.add("Gym", fixed=True, time="18:00")
    client.do("resize", id=gym, to="2026-12-28T18:45")
    assert client.times()[1] == "Gym 18:00-18:45"
    long = client.add("Long", 240)
    client.do("resize", "failed", id=long, to="2026-12-28T18:45")


def test_dragging_a_whole_routine(client):
    gym = client.add("Gym", fixed=True, time="18:00", repeat=[0, 1, 2])
    client.do("move", id=gym, to="2026-12-28T17:00", every=True)
    assert client.times() == client.times(1) == ["Gym 17:00-18:00"]
    client.do("move", id=gym, to="2026-12-28T16:00")
    assert client.times() == ["Gym 16:00-17:00"] and client.times(1) == ["Gym 17:00-18:00"]


def test_the_web_ui_is_served_once_it_is_there(client, tmp_path):
    site = tmp_path / "web"
    http = TestClient(create_app(client.desk, site=site), base_url="http://localhost:4747")
    assert "donna-server web" in http.get("/").text
    (site / "assets").mkdir(parents=True)
    (site / "index.html").write_text("<p>Hi")
    (site / "assets" / "a.js").write_text("1")
    assert http.get("/").text == "<p>Hi" and http.get("/").headers["cache-control"] == "no-cache"
    assert "immutable" in http.get("/assets/a.js").headers["cache-control"]
    assert http.get("/nothing").status_code == 404
    assert http.get("/api/plan").status_code == 200


def test_fetching_the_web_ui(tmp_path):
    source, folder = tmp_path / "source", tmp_path / "data" / "web"

    def git(*words):
        who = ["-c", "user.name=a", "-c", "user.email=a@b"]
        subprocess.run(["git", "-C", source, *who, *words], check=True, capture_output=True)

    source.mkdir()
    git("init", "-b", "built")
    for text in ("one", "two"):
        (source / "index.html").write_text(text)
        git("add", ".")
        git("commit", "-m", text)
        fetch(folder, (str(tmp_path / "nowhere"), str(source)))
        assert (folder / "index.html").read_text() == text
    with pytest.raises(SiteError):
        fetch(folder, (str(tmp_path / "nowhere"),))
    assert (folder / "index.html").read_text() == "two"
    assert [p.name for p in folder.parent.iterdir()] == ["web"]
    assert [p.name for p in folder.iterdir()] == ["index.html"]


def test_the_web_ui_comes_with_installing(pc, monkeypatch):
    assert "Getting the web UI" in pc.do("install")
    assert "Getting the web UI" not in pc.do("restart")

    def fails(folder):
        raise SiteError("no internet")

    monkeypatch.setattr(server_main, "fetch", fails)
    assert "no internet" in pc.do("web", code=1)
    (pc.home / ".local/share/donna/web").rmdir()
    assert "works without it" in pc.do("restart")
    assert pc.active


def test_the_day_and_the_time_of_a_deadline_can_be_typed_apart(client):
    def deadline(before, **typed):
        found = form(client, form=before, fields=typed)["form"]
        return found, (found["deadline_date"], found["deadline_time"])

    task, both = deadline({"title": "Read"}, deadline_time="6pm")
    assert both == ("2026-12-28", "18:00")
    task, both = deadline(task, deadline_day="wed")
    assert both == ("2026-12-30", "18:00")
    _, both = deadline(task, deadline_time="")
    assert both == ("2026-12-30", None)
    _, both = deadline(task, deadline_day="")
    assert both == (None, None)
