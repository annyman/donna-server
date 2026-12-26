"""Decisions, made on this PC by clef-flash through Ollama.

clef-flash can't write text. It picks between the options it is given and says how sure it is.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass

import httpx

from .config import Credentials
from .model import HIGH, LOW

log = logging.getLogger(__name__)

INTENTS = {
    "add": "Put something new on the calendar: a task, event, routine or reminder",
    "change": "Move, reschedule, rename or edit something already on the calendar",
    "cancel": "Remove something from the calendar because it is no longer wanted",
    "missed": "Report that something was not done, not finished, or only partly done",
    "done": "Report that something is finished",
    "view": "Ask what is on the calendar",
    "undo": "Take back the last change made to the calendar",
    "pause": "Stop now for a meal, nap or break",
    "back": "Back from a break",
    "lost": "Lost time, did nothing for a while",
    "hours": "How late they can work today",
}
VIEWS = {
    "today": "Today",
    "tomorrow": "Tomorrow",
    "this_week": "This week as a whole",
    "next_week": "Next week as a whole",
    "monday": "The coming Monday",
    "tuesday": "The coming Tuesday",
    "wednesday": "The coming Wednesday",
    "thursday": "The coming Thursday",
    "friday": "The coming Friday",
    "saturday": "The coming Saturday",
    "sunday": "The coming Sunday",
    "other": "Some other date",
}
ALL_TODAY = "all_today"
NONE = "none"
# clef-flash reads a whole request at once, and Ollama may give it only 512 tokens for that.
# So each question goes in its own request, and lists of entries stay short.
MAX_ENTRIES = 8


class ClefError(Exception):
    """clef-flash couldn't be reached or gave an unusable answer."""


class TooLong(Exception):
    """The sentence doesn't fit in clef-flash's input, so trying again won't help."""


@dataclass
class Guess:
    value: object
    confidence: float


@dataclass
class Route:
    intent: Guess
    view: Guess
    whole_series: Guess
    partly_done: Guess


@dataclass
class Traits:
    reminder: Guess
    demand: Guess
    priority: Guess
    splittable: Guess
    urgent: Guess


def _yes_no(instructions: str, no: str, yes: str) -> dict:
    return {
        "type": "noul",
        "instructions": instructions,
        "criteria": {"false": no, "true": yes},
    }


class Clef:
    def __init__(self, credentials: Credentials, client: httpx.Client | None = None):
        self.credentials = credentials
        # Ollama is on this PC, so a proxy meant for the internet must not be used.
        self.client = client or httpx.Client(timeout=120, trust_env=False)

    def route(self, sentence: str) -> Route:
        answers = self._ask(
            {"sentence": sentence},
            {
                "intent": {
                    "type": "choice",
                    "instructions": "What does the person want their calendar app to do?",
                    "criteria": INTENTS,
                },
                "view": {
                    "type": "choice",
                    "instructions": "If they are asking to see the calendar, which part?",
                    "criteria": VIEWS,
                },
                "whole_series": _yes_no(
                    "Is this about every repeat of a routine, or a single occasion?",
                    "One occasion, or something that does not repeat",
                    "Every repeat from now on, for example 'stop gym' or 'move all my classes'",
                ),
                "partly_done": _yes_no(
                    "If they report on a task, was part of it done?",
                    "None of it was done, or they do not say",
                    "Some of it was done, or they say how much is left",
                ),
            },
        )
        return Route(
            intent=_choice(answers, "intent", INTENTS),
            view=_choice(answers, "view", VIEWS),
            whole_series=_boolean(answers, "whole_series"),
            partly_done=_boolean(answers, "partly_done"),
        )

    def traits(self, title: str, sentence: str) -> Traits:
        answers = self._ask(
            {"task": title, "sentence": sentence},
            {
                "reminder": _yes_no(
                    "Is the item a reminder or something that takes up time?",
                    "A task or event that takes up time",
                    "Only a reminder: a nudge at a moment, such as 'remind me to call mum'",
                ),
                "demand": {
                    "type": "score",
                    "instructions": "How mentally demanding is the item?",
                    "criteria": [
                        "Light: chores, errands, rest, routine messages",
                        "Moderate: meetings, exercise, ordinary work",
                        "Heavy: deep focus, hard study, difficult writing, exams",
                    ],
                },
                "priority": {
                    "type": "score",
                    "instructions": "How important is the item?",
                    "criteria": [
                        "Low: nice to do, no harm if it slips",
                        "Normal: should get done",
                        "High: serious consequences if it is not done",
                    ],
                },
                "splittable": _yes_no(
                    "Can the item be done in separate sittings?",
                    "No: it must happen in one go, such as a call, class, meal or exam",
                    "Yes: it can be paused and continued later, such as studying or tidying",
                ),
                "urgent": _yes_no(
                    "Does the person need to start this immediately?",
                    "No, or they do not say so",
                    "Yes: they say now, right away, urgent or an emergency",
                ),
            },
        )
        return Traits(
            reminder=_boolean(answers, "reminder"),
            demand=_level(answers, "demand"),
            priority=_level(answers, "priority"),
            splittable=_boolean(answers, "splittable"),
            urgent=_boolean(answers, "urgent"),
        )

    def which(self, sentence: str, candidates: dict[str, str], allow_all_today=False) -> Guess:
        """Which calendar entry the sentence is about. The value is a key, or None."""
        options = dict(candidates)
        if allow_all_today:
            options[ALL_TODAY] = "Everything planned today, not one entry in particular"
        options[NONE] = "None of these entries"
        answers = self._ask(
            {"sentence": sentence},
            {
                "entry": {
                    "type": "choice",
                    "instructions": "Which calendar entry is the person talking about?",
                    "criteria": options,
                }
            },
        )
        guess = _choice(answers, "entry", options)
        return Guess(None if guess.value == NONE else guess.value, guess.confidence)

    def _ask(self, state: dict, questions: dict) -> dict:
        answers = {}
        for name, question in questions.items():
            answers.update(self._send(state, {name: question}))
        return answers

    def _send(self, state: dict, questions: dict) -> dict:
        url = f"{self.credentials.ollama_url}/v1/systemone"
        model = self.credentials.clef_model
        log.debug("clef-flash is asked about %s: %s", ", ".join(questions), json.dumps(state))
        try:
            reply = self.client.post(
                url, json={"model": model, "state": state, "questions": questions}
            )
        except httpx.HTTPError as error:
            log.debug("Ollama request failed: %r", error)
            raise ClefError(
                f"I can't reach Ollama at {self.credentials.ollama_url}. Is it running?"
            ) from None
        log.debug("clef-flash reply %s: %s", reply.status_code, reply.text)
        if reply.status_code == 404:
            raise ClefError(
                f"Ollama doesn't have {model}, or is older than 0.35."
                f" Update Ollama, then run: ollama pull {model}"
            )
        if "too large to process" in reply.text:
            raise TooLong("That's too long for clef-flash to read. Try saying it in fewer words.")
        try:
            reply.raise_for_status()
            return reply.json()["answers"]
        except (httpx.HTTPStatusError, ValueError, KeyError, TypeError):
            raise ClefError(f"Ollama gave an error: {reply.text[:200]}") from None


def _read(answers: dict, name: str, key: str):
    try:
        return answers[name][key]
    except (KeyError, TypeError):
        raise ClefError(f"clef-flash didn't answer the {name!r} question.") from None


def _choice(answers: dict, name: str, options: dict) -> Guess:
    value = _read(answers, name, "choice")
    if value not in options:
        raise ClefError(f"clef-flash gave an unknown answer: {value!r}")
    # The probability of the chosen option is comparable across question types.
    probability = (answers[name].get("probabilities") or {}).get(value)
    if probability is None:
        probability = _read(answers, name, "confidence")
    return Guess(value, float(probability))


def _boolean(answers: dict, name: str) -> Guess:
    probability = float(_read(answers, name, "noul"))
    return Guess(probability >= 0.5, max(probability, 1 - probability))


def _level(answers: dict, name: str) -> Guess:
    score = float(_read(answers, name, "score"))
    level = min(HIGH, max(LOW, LOW + round(score)))
    return Guess(level, float(_read(answers, name, "confidence")))
