"""Try sentences about repeating tasks against the real models and compare with what's expected.

    uv run python scripts/live_check.py

Uses the models and key from .env, but its own empty calendar and a pretend clock, so your
calendar isn't touched. It makes about 15 short requests to the cloud model.
"""

from __future__ import annotations

import io
import re
import sys
import time
from datetime import datetime

from rich.console import Console

from donna.app import Donna
from donna.config import Settings, load_credentials
from donna.decide import Clef
from donna.extract import Extractor
from donna.store import Store
from donna.views import Screen

SATURDAY = datetime(2026, 12, 26, 20, 15)
MONDAY = datetime(2026, 12, 28, 20, 0)
STEPS = [
    (
        SATURDAY,
        "gym every mon, wed and fri at 6pm for 1h",
        """\
Added repeating Gym: Monday 28 Dec, 6:00 PM - 7:00 PM.
  Priority: Medium   Load: Medium
  On every Mon, Wed, Fri.""",
    ),
    (
        SATURDAY,
        "revise maths every day at 4pm for 1h until thursday",
        """\
Added repeating Revise maths: Tomorrow, Sun 27 Dec, 4:00 PM - 5:00 PM.
  Priority: Medium   Load: High
  On Sun 27 Dec, Mon 28 Dec, Tue 29 Dec, Wed 30 Dec, Thu 31 Dec.""",
    ),
    (
        SATURDAY,
        "remind me to take my vitamins every day at 9am",
        """\
Added repeating Take my vitamins: Tomorrow, Sun 27 Dec, 9:00 AM.
  On every day.""",
    ),
    (
        SATURDAY,
        "move monday's gym to 7pm",
        """\
Changed Gym: Monday 28 Dec, 7:00 PM - 8:00 PM.
  Priority: Medium   Load: Medium""",
    ),
    (
        SATURDAY,
        "move all my gym sessions to 7am",
        """\
Changed every Gym: Monday 28 Dec, 7:00 AM - 8:00 AM.
  Priority: Medium   Load: Medium""",
    ),
    (SATURDAY, "skip gym on wednesday", "Cancelled Gym."),
    (MONDAY, "i didn't go to the gym", "No problem. Skipped Gym."),
    (MONDAY, "stop gym", "Stopped every Gym from now on."),
]


class Unanswered:
    """Notes each question and answers none of them."""

    def __init__(self, console: Console):
        self.console = console

    def say(self, text: str) -> None:
        self.console.print(text, markup=False)

    def ask(self, question: str) -> None:
        self.say(f"[asked: {question}]")

    def choose(self, question: str, options: list[str]) -> None:
        self.say(f"[asked: {question} {options}]")


def essentials(output: str) -> str:
    """The output without the priority and load, which are the models' opinion."""
    return re.sub(r"\n  Priority: .*", "", output)


def main(clef: Clef, extractor: Extractor) -> int:
    now = SATURDAY
    out = io.StringIO()
    console = Console(file=out, width=200, highlight=False)
    donna = Donna(
        Store(":memory:"),
        Settings(),
        clef,
        extractor,
        Screen(console),
        Unanswered(console),
        clock=lambda: now,
    )
    matched = 0
    for moment, sentence, expected in STEPS:
        now = moment
        out.seek(0)
        out.truncate()
        started = time.monotonic()
        donna.run(sentence)
        # The new timetable follows a blank line. Only what was understood is compared.
        lines = out.getvalue().strip().split("\n\n")[0].splitlines()
        actual = "\n".join(line for line in lines if "To take this back" not in line)
        same = essentials(actual) == essentials(expected)
        matched += same
        verdict = "SAME" if actual == expected else "SAME, other levels" if same else "DIFFERENT"
        print(f'\n[{verdict}] {time.monotonic() - started:.1f}s  donna "{sentence}"\n{actual}')
        if actual != expected:
            print(f"-- expected:\n{expected}")
    print(f"\n{matched} of {len(STEPS)} as expected")
    return 0 if matched == len(STEPS) else 1


if __name__ == "__main__":
    credentials = load_credentials()
    print(f"{credentials.clef_model} and {credentials.llm_model}, on a throwaway calendar")
    sys.exit(main(Clef(credentials), Extractor(credentials)))
