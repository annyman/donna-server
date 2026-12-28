"""Fetches the web UI, which is built and published by the donna-web repository."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

SOURCE = "https://github.com/annyman/donna-web"
BRANCH = "built"


class SiteError(Exception):
    """The web UI couldn't be fetched, and what was there is still there."""


def fetch(folder: Path, source: str = SOURCE) -> None:
    """Put the latest web UI in a folder, in place of any that is there.

    It uses git, so that it can be reached for as long as the repository is private.
    """
    folder.parent.mkdir(parents=True, exist_ok=True)
    fresh = Path(tempfile.mkdtemp(prefix=".web-", dir=folder.parent))
    clone = ["git", "clone", "--quiet", "--depth", "1", "--branch", BRANCH, source, str(fresh)]
    try:
        if subprocess.run(clone).returncode:
            raise SiteError(f"I couldn't get the web UI from {source}.")
        if not (fresh / "index.html").exists():
            raise SiteError(f"There's no web UI in {source}.")
        shutil.rmtree(fresh / ".git")
        fresh.chmod(0o755)
        if folder.exists():
            shutil.rmtree(folder)
        fresh.rename(folder)
    except FileNotFoundError:
        raise SiteError("I need git to get the web UI: sudo dnf install git") from None
    finally:
        shutil.rmtree(fresh, ignore_errors=True)
