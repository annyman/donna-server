from datetime import date, datetime, time, timedelta

import pytest

from donna.sweep import read_sweep

NOW = datetime(2026, 12, 26, 14, 0)  # a Saturday
SAT, SUN = date(2026, 12, 26), date(2026, 12, 27)


@pytest.mark.parametrize(
    "sentence, day, after, before, kept",
    [
        ("clear everything after special classes tomorrow", SUN, "special classes", None, []),
        ("clear everything tomorrow after special classes", SUN, "special classes", None, []),
        ("can you cancel everything after 3 tomorrow", SUN, time(15), None, []),
        ("clear everything after 3 pm", SAT, time(15), None, []),
        ("clear my day", SAT, None, None, []),
        ("clear the rest of the day", SAT, None, None, []),
        ("clear tomorrow", SUN, None, None, []),
        ("clear tomorrow's schedule", SUN, None, None, []),
        ("clear my schedule for tomorrow", SUN, None, None, []),
        ("cancel all my tasks on sunday", SUN, None, None, []),
        ("clear tomorrow evening", SUN, time(17), None, []),
        ("clear my afternoon", SAT, time(12), time(17), []),
        ("clear everything between 2 and 5 tomorrow", SUN, time(14), time(17), []),
        ("clear everything before lunch tomorrow", SUN, None, "lunch", []),
        ("clear tomorrow except gym and the meeting", SUN, None, None, ["gym", "meeting"]),
        ("clear everything on 4 jan", date(2027, 1, 4), None, None, []),
        ("clear everything after 5 on 4th jan", date(2027, 1, 4), time(17), None, []),
    ],
)  # fmt: skip
def test_what_to_clear(sentence, day, after, before, kept):
    sweep = read_sweep(sentence, NOW)
    assert (sweep.first, sweep.last) == (day, day)
    assert (sweep.after, sweep.before, sweep.kept) == (after, before, kept)


@pytest.mark.parametrize(
    "sentence, first",
    [
        ("cancel everything next week", date(2026, 12, 28)),
        ("clear the week of 6 jan", date(2027, 1, 4)),
        ("clear everything in the week after next", date(2027, 1, 4)),
    ],
)
def test_a_whole_week(sentence, first):
    sweep = read_sweep(sentence, NOW)
    assert (sweep.first, sweep.last) == (first, first + timedelta(days=6))


@pytest.mark.parametrize(
    "sentence",
    [
        "cancel gym",
        "cancel all my gym classes",
        "cancel the meeting tomorrow",
        "remove draw after tomorrow",
        "cancel the day trip",
        "cancel schedule review",
        "clear the table for 10 min",
        "clear out the garage tomorrow for 2h",
        "what's on tomorrow",
    ],
)
def test_one_thing_is_not_a_sweep(sentence):
    assert read_sweep(sentence, NOW) is None


@pytest.mark.parametrize(
    "sentence", ["clear everything about physics", "clear everything boring tomorrow"]
)
def test_unclear_words_are_returned(sentence):
    assert isinstance(read_sweep(sentence, NOW), str)
