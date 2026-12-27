"""The `donna` command."""

from __future__ import annotations

import logging
import sys

from rich.console import Console
from rich.logging import RichHandler
from rich.markup import escape

from .app import Donna
from .config import ConfigError, database_path, load_credentials, load_settings
from .decide import Clef
from .extract import Extractor
from .store import ConflictError, Store
from .views import Screen

log = logging.getLogger(__name__)

HELP = """\
Tell Donna what you want in your own words:

  donna "study physics 2h by friday"
  donna "gym every mon, wed and fri at 6pm for 1h"
  donna "remind me to call mum tomorrow at 11"
  donna "move gym to 7"
  donna "didn't finish physics"
  donna "what's on thursday?"
  donna "show me the week of 4 jan"
  donna "clear everything after lunch tomorrow"
  donna "undo"

When the day doesn't go to plan:

  donna "having lunch now, 40 min"
  donna "taking a break"             then later: donna "i'm back"
  donna "i did nothing since 3"
  donna "i only did drawing"
  donna "i can work till 11 today"

On its own, donna shows today.

Add --dev to see what each model was asked and answered, and full errors:

  donna --dev "study physics 2h by friday"
"""


class Terminal:
    """Asks questions at the prompt. An empty line or Ctrl-C means no answer."""

    def __init__(self, console: Console):
        self.console = console

    def say(self, text: str) -> None:
        self.console.print(escape(text))

    def ask(self, question: str) -> str | None:
        try:
            return self.console.input(f"{escape(question)} ").strip() or None
        except (EOFError, KeyboardInterrupt):
            self.console.print()
            return None

    def choose(self, question: str, options: list[str]) -> int | None:
        self.say(question)
        for number, option in enumerate(options, 1):
            suggested = " (suggested)" if number == 1 else ""
            self.say(f"  {number}. {option}{suggested}")
        while answer := self.ask(f"Pick 1-{len(options)}, or press Enter to change nothing:"):
            if answer.isdecimal() and 1 <= int(answer) <= len(options):
                return int(answer) - 1
        return None


def show_logs(console: Console) -> None:
    """Print every step. The key travels only in a header, which is never logged."""
    handler = RichHandler(console=console, show_path=False, log_time_format="%H:%M:%S")
    logger = logging.getLogger("donna")
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)


def main() -> None:
    words = sys.argv[1:]
    dev = "--dev" in (words[:1] + words[-1:])
    if dev:
        words.remove("--dev")
    if words in (["--help"], ["-h"]):
        print(HELP)
        return
    console = Console(highlight=False)
    if dev:
        show_logs(console)
    try:
        ok = start(console).run(" ".join(words))
    except (ConfigError, ConflictError) as error:
        log.debug("stopped", exc_info=True)
        console.print(escape(str(error)))
        sys.exit(1)
    except KeyboardInterrupt:
        console.print("\nStopped. Nothing was changed.")
        sys.exit(130)
    except Exception as error:
        log.debug("unexpected error", exc_info=True)
        console.print(f"Something went wrong in Donna: {escape(repr(error))}")
        if not dev:
            console.print("Run the same thing with --dev after donna to see the details.")
        sys.exit(1)
    sys.exit(0 if ok else 1)


def start(console: Console) -> Donna:
    credentials = load_credentials()
    settings = load_settings()
    log.debug(
        "cloud model %s at %s, key %s",
        credentials.llm_model,
        credentials.llm_url,
        "set" if credentials.llm_key else "missing",
    )
    log.debug("local model %s at %s", credentials.clef_model, credentials.ollama_url)
    log.debug("calendar %s, settings %s", database_path(), settings)
    return Donna(
        Store(database_path()),
        settings,
        Clef(credentials),
        Extractor(credentials),
        Screen(console),
        Terminal(console),
    )
