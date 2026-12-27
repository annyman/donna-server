"""The `donna-server` command."""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import sys
from pathlib import Path

import uvicorn

from ..config import load_server
from .desk import Desk
from .web import create_app

HELP = """\
donna-server            run in this terminal
donna-server install    run in the background from now on, starting when you log in
donna-server uninstall  stop doing that
"""

UNIT = """\
[Unit]
Description=Donna, a personal scheduler

[Service]
ExecStart="{command}"
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
"""
NAME = "donna-server.service"


def tailnet_name() -> str | None:
    """This PC's name on the user's tailnet, if it is on one."""
    try:
        found = subprocess.run(
            ["tailscale", "status", "--json"], capture_output=True, timeout=5, check=True
        )
        return json.loads(found.stdout)["Self"]["DNSName"].rstrip(".") or None
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        return None


def unit_path() -> Path:
    return Path.home() / ".config" / "systemd" / "user" / NAME


def _systemctl(*words: str) -> None:
    subprocess.run(["systemctl", "--user", *words], check=True)


def install(port: int) -> None:
    command = shutil.which("donna-server") or str(Path(sys.argv[0]).resolve())
    path = unit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # % starts a code in unit files.
    path.write_text(UNIT.format(command=command.replace("%", "%%")))
    _systemctl("daemon-reload")
    _systemctl("enable", NAME)
    _systemctl("restart", NAME)
    print(f"Donna is running at http://localhost:{port}, and will start when you log in.")
    print(f"To see what it's doing: journalctl --user -u {NAME} -f")
    if name := tailnet_name():
        print(f"\nTo reach it from your phone at https://{name}, run this once:")
        print(f"  tailscale serve --bg --https=443 localhost:{port}")


def uninstall() -> None:
    _systemctl("disable", "--now", NAME)
    unit_path().unlink(missing_ok=True)
    _systemctl("daemon-reload")
    print("Donna no longer runs in the background. Your calendar is still there.")


class Server(uvicorn.Server):
    async def shutdown(self, sockets=None) -> None:
        await self.config.app.state.changes.close()
        await super().shutdown(sockets)


def main() -> None:
    words = sys.argv[1:]
    server = load_server()
    if words in (["install"], ["uninstall"]):
        try:
            install(server.port) if words == ["install"] else uninstall()
        except (OSError, subprocess.CalledProcessError) as error:
            sys.exit(f"That didn't work: {error}")
        return
    if words:
        print(HELP)
        sys.exit(0 if words in (["--help"], ["-h"]) else 2)
    logging.basicConfig(level=logging.WARNING, format="%(name)s: %(message)s")
    logging.getLogger("donna").setLevel(logging.DEBUG)  # for clients that ask to see the steps
    logging.getLogger().handlers[0].setLevel(logging.WARNING)
    hosts = set(server.hosts)
    if name := tailnet_name():
        hosts.add(name)
    print(f"Starting Donna at http://localhost:{server.port}", flush=True)
    config = uvicorn.Config(
        create_app(Desk(), hosts, server.site),
        host="127.0.0.1",
        port=server.port,
        log_level="warning",
        timeout_graceful_shutdown=5,
    )
    running = Server(config)
    running.run()
    if not running.started:
        sys.exit(1)  # the reason, such as a port in use, has been printed
