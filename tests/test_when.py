from datetime import date

import pytest

from donna.when import read_days

TODAY = date(2026, 12, 26)  # a Saturday


@pytest.mark.parametrize(
    ("sentence", "first", "last"),
    [
        ("next to next week", "2027-01-04", "2027-01-10"),
        ("the next next week", "2027-01-04", "2027-01-10"),
        ("the week after next", "2027-01-04", "2027-01-10"),
        ("what's on in 3 weeks", "2027-01-11", "2027-01-17"),
        ("two weeks from now", "2027-01-04", "2027-01-10"),
        ("gimme the schedule for 4th jan week", "2027-01-04", "2027-01-10"),
        ("the week of Jan 1", "2026-12-28", "2027-01-03"),
        ("4th of January", "2027-01-04", "2027-01-04"),
        ("what did i do on 20 december", "2026-12-20", "2026-12-20"),
        ("what's on 29 feb 2028", "2028-02-29", "2028-02-29"),
    ],
)
def test_clear_wordings(sentence, first, last):
    assert read_days(sentence, TODAY) == (date.fromisoformat(first), date.fromisoformat(last))


@pytest.mark.parametrize(
    "sentence",
    [
        "next week",
        "this week",
        "thursday",
        "the 4th week of january",
        "january",
        "4 jan to 10 jan",
        "from 4 to 10 jan",
        "2 weeks from 4 jan",
        "31 feb",
        "may i see thursday",
    ],
)
def test_the_rest_is_left_to_the_models(sentence):
    assert read_days(sentence, TODAY) is None
