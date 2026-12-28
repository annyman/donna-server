"""Fetches the web UI, which is built and published by the donna-web repository."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

# Whichever way git is signed in to GitHub.
SOURCES = ("https://github.com/annyman/donna-web", "git@github.com:annyman/donna-web.git")
# A password typed here wouldn't work with GitHub, so git shouldn't ask.
QUIET = {"GIT_TERMINAL_PROMPT": "0", "GIT_SSH_COMMAND": "ssh -o BatchMode=yes"}
BRANCH = "built"


class SiteError(Exception):
    """The web UI couldn't be fetched, and what was there is still there."""


def fetch(folder: Path, sources: tuple[str, ...] = SOURCES) -> None:
    """Put the latest web UI in a folder, in place of any that is there.

    It uses git, so that it can be reached for as long as the repository is private.
    """
    folder.parent.mkdir(parents=True, exist_ok=True)
    fresh = Path(tempfile.mkdtemp(prefix=".web-", dir=folder.parent))
    try:
        problems = []
        for source in sources:
            if not (problem := _clone(source, fresh)):
                break
            problems.append(problem)
        else:
            raise SiteError("I couldn't get the web UI.\n" + "\n".join(problems))
        if not (fresh / "index.html").exists():
            raise SiteError("There's no page in the web UI that I got.")
        shutil.rmtree(fresh / ".git")
        fresh.chmod(0o755)
        if folder.exists():
            shutil.rmtree(folder)
        fresh.rename(folder)
    except FileNotFoundError:
        raise SiteError("I need git to get the web UI: sudo dnf install git") from None
    finally:
        shutil.rmtree(fresh, ignore_errors=True)


def _clone(source: str, folder: Path) -> str | None:
    """Fill the folder, or say why not."""
    command = ["git", "clone", "--quiet", "--depth", "1", "--branch", BRANCH, source, str(folder)]
    done = subprocess.run(command, env=QUIET | os.environ, capture_output=True, text=True)
    return f"{source}: {done.stderr.strip()}" if done.returncode else None
