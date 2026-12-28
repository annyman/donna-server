from datetime import date, time

import pytest

from donna.agenda import length
from donna.typed import (
    Unclear,
    read_day,
    read_days,
    read_length,
    read_level,
    read_time,
    read_when,
)

MONDAY = date(2026, 12, 28)


@pytest.mark.parametrize(
    "text, found",
    [
        ("6pm", time(18)),
        ("6:30 PM", time(18, 30)),
        ("12am", time(0)),
        ("12 pm", time(12)),
        ("18:05", time(18, 5)),
        ("6 p.m.", time(18)),
        ("noon", time(12)),
    ],
)
def test_times(text, found):
    assert read_time(text) == found


@pytest.mark.parametrize("text", ["6", "13pm", "0am", "25:00", "6:75pm", "", "soon"])
def test_times_that_are_not_clear(text):
    with pytest.raises(Unclear):
        read_time(text)


@pytest.mark.parametrize(
    "text, minutes",
    [("90", 90), ("45m", 45), ("45 min", 45), ("2h", 120), ("1.5h", 90), ("1h30", 90)]
    + [("1h 30m", 90), ("1 hour 5 minutes", 65), ("2 hours", 120)],
)
def test_lengths(text, minutes):
    assert read_length(text) == minutes


@pytest.mark.parametrize("text", ["0", "h", "two", "", "-5", "3 days"])
def test_lengths_that_are_not_clear(text):
    with pytest.raises(Unclear):
        read_length(text)


def test_what_is_written_can_be_read():
    for minutes in range(1, 700):
        assert read_length(length(minutes)) == minutes


@pytest.mark.parametrize(
    "text, found",
    [
        ("today", MONDAY),
        ("tomorrow", date(2026, 12, 29)),
        ("mon", MONDAY),
        ("Sunday", date(2027, 1, 3)),
        ("4 jan", date(2027, 1, 4)),
        ("Jan 4th", date(2027, 1, 4)),
        ("28 december", MONDAY),
        ("1 mar 2028", date(2028, 3, 1)),
        ("29 feb", date(2028, 2, 29)),
        ("2027-02-03", date(2027, 2, 3)),
    ],
)
def test_days(text, found):
    assert read_day(text, MONDAY) == found


@pytest.mark.parametrize("text", ["", "someday", "31 feb", "2027-02-31", "4 marbles", "4"])
def test_days_that_are_not_clear(text):
    with pytest.raises(Unclear):
        read_day(text, MONDAY)


@pytest.mark.parametrize(
    "text, day, at",
    [
        ("fri 6pm", date(2027, 1, 1), time(18)),
        ("6 pm on fri", date(2027, 1, 1), time(18)),
        ("to 18:30", None, time(18, 30)),
        ("4 jan at 7am", date(2027, 1, 4), time(7)),
        ("tomorrow", date(2026, 12, 29), None),
    ],
)
def test_days_with_times(text, day, at):
    assert read_when(text, MONDAY) == (day, at)


def test_a_bare_hour_is_not_a_time():
    with pytest.raises(Unclear):
        read_when("to 7", MONDAY)


def test_repeats_and_levels():
    assert read_days("mon, wed and fri") == [0, 2, 4]
    assert read_days("weekdays") == [0, 1, 2, 3, 4]
    assert read_days("day") == list(range(7))
    assert [read_level(t) for t in ("low", "M", "3")] == [1, 2, 3]
    for read in (read_days, read_level):
        with pytest.raises(Unclear):
            read("often")
