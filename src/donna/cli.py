"""The `donna` command."""

from __future__ import annotations

import sys

from rich.console import Console
from rich.markup import escape

from .app import Donna
from .config import ConfigError, database_path, load_credentials, load_settings
from .decide import Clef
from .extract import Extractor
from .store import ConflictError, Store

HELP = """\
Tell Donna what you want in your own words:

  donna "study physics 2h by friday"
  donna "gym every mon, wed and fri at 6pm for 1h"
  donna "remind me to call mum tomorrow at 11"
  donna "move gym to 7"
  donna "didn't finish physics"
  donna "what's on thursday?"
  donna "undo"

On its own, donna shows today."""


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


def main() -> None:
    words = sys.argv[1:]
    if words in (["--help"], ["-h"]):
        print(HELP)
        return
    console = Console(highlight=False)
    try:
        credentials = load_credentials()
        donna = Donna(
            Store(database_path()),
            load_settings(),
            Clef(credentials),
            Extractor(credentials),
            console,
            Terminal(console),
        )
        ok = donna.run(" ".join(words))
    except (ConfigError, ConflictError) as error:
        console.print(escape(str(error)))
        sys.exit(1)
    except KeyboardInterrupt:
        console.print("\nStopped. Nothing was changed.")
        sys.exit(130)
    sys.exit(0 if ok else 1)
