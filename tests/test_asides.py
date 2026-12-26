from datetime import datetime

import pytest

from donna.asides import BACK, HOURS, LOST, PAUSE, read_aside

NOW = datetime(2026, 12, 28, 18, 0)
CLOSES = datetime(2026, 12, 28, 21, 0)


def read(sentence):
    return read_aside(sentence, NOW, CLOSES)


@pytest.mark.parametrize(
    "sentence, title, minutes",
    [
        ("I'm having lunch now, 40 min", "Lunch", 40),
        ("having dinner for half an hour", "Dinner", 30),
        ("im having a meal now for 1h", "Meal", 60),
        ("eating lunch 45 mintues", "Lunch", 45),
        ("taking a 10 min break", "Break", 10),
        ("taking a break", "Break", None),
        ("going for a walk for 1h30", "Walk", 90),
        ("ok i'm taking a quick nap now", "Nap", None),
        ("lunch now", "Lunch", None),
    ],
)
def test_breaks(sentence, title, minutes):
    aside = read(sentence)
    assert (aside.kind, aside.title, aside.minutes) == (PAUSE, title, minutes)


@pytest.mark.parametrize("sentence", ["I'm back", "back", "ok im back now!", "i'm back from lunch"])
def test_back(sentence):
    assert read(sentence).kind == BACK


@pytest.mark.parametrize(
    "sentence, hour, minute, kept",
    [
        ("I did nothing since 3", 15, 0, None),
        ("i haven't done anything since 3:30 pm", 15, 30, None),
        ("got no work done since 11", 11, 0, None),
        ("i got distracted for an hour", 17, 0, None),
        ("i wasted 45 min", 17, 15, None),
        ("I only did drawing", 0, 0, "drawing"),
        ("i did nothing except the drawing today", 0, 0, "drawing"),
        ("i only did drawing since 2", 14, 0, "drawing"),
    ],
)
def test_lost_time(sentence, hour, minute, kept):
    aside = read(sentence)
    assert aside.kind == LOST
    assert (aside.since.hour, aside.since.minute, aside.kept) == (hour, minute, kept)


@pytest.mark.parametrize(
    "sentence, end",
    [
        ("I can work till 11 today", "28 23:00"),
        ("i can work until 10:30 pm", "28 22:30"),
        ("i can only work till 7 today", "28 19:00"),
        ("i can work till midnight", "29 00:00"),
        ("i can work till 1 am", "29 00:00"),
        ("i can work till 11 tomorrow", "29 23:00"),
    ],
)
def test_working_hours(sentence, end):
    aside = read(sentence)
    assert aside.kind == HOURS and f"{aside.end:%d %H:%M}" == end


@pytest.mark.parametrize(
    "sentence",
    [
        "lunch with sam tomorrow at 1 for 1h",
        "having lunch with sam at 1",
        "walk the dog for 30 min",
        "going for a walk tomorrow",
        "take a walk every day for 30 min",
        "i only did half of drawing",
        "i only finished 20 min of maths",
        "i didn't do the drawing",
        "i did nothing today",
        "study physics until 5",
        "work on the mini project for 2h",
        "find my lost keys for 20 min",
        "back workout for 1h",
        "move lunch to 2",
        "cancel dinner",
        "what's on today",
        "",
    ],
)
def test_other_sentences_are_left_to_the_models(sentence):
    assert read(sentence) is None
