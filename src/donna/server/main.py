"""The `donna-server` command."""

from __future__ import annotations

import contextlib
import json
import logging
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import uvicorn

from ..config import ConfigError, database_path, load_credentials, load_server
from ..config import Server as ServerSettings
from .desk import Desk
from .site import SiteError, fetch
from .web import create_app

HELP = """\
In the background:

  donna-server install      start now, and whenever you log in
  donna-server uninstall    stop doing that. Your calendar stays
  donna-server start
  donna-server stop         until you start it or log in again
  donna-server restart      after a git pull
  donna-server status       is it running, and can it reach what it needs?
  donna-server web          get the latest web UI
  donna-server logs         what it said lately. Add -f to keep watching

In this terminal, until you press Ctrl-C:

  donna-server
  donna-server --port 4750  somewhere else, only this time
  donna-server --dev        show what each model is asked and answers

These need no sudo: Donna runs as you.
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
PATIENCE = 10  # seconds to start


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


def _is(state: str) -> bool:
    """Whether systemd calls the service "active" or "enabled"."""
    found = subprocess.run(["systemctl", "--user", f"is-{state}", NAME], capture_output=True)
    return found.returncode == 0


def answers(port: int) -> bool:
    """Whether a Donna is listening here, whoever started it."""
    try:
        reply = httpx.get(f"http://127.0.0.1:{port}/api/now", timeout=5, trust_env=False)
        return reply.is_success and "current" in reply.json()
    except (httpx.HTTPError, ValueError):
        return False


def _in_use(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


def _wait_until_up(port: int) -> None:
    for _ in range(PATIENCE * 5):
        if answers(port) and _is("active"):
            return
        time.sleep(0.2)
    sys.exit("Donna didn't start. To see why: donna-server logs")


def _needs_install() -> None:
    if not unit_path().exists():
        sys.exit("Donna isn't set up to run in the background yet. Run: donna-server install")


def _free_the_port(port: int) -> None:
    """Refuse to start in the background while something else is in the way."""
    if _in_use(port) and not _is("active"):
        sys.exit(_taken(port))


def _taken(port: int) -> str:
    if not answers(port):
        return (
            f"Another program is using port {port}. Set DONNA_PORT in .env to a free one,"
            " or try one with: donna-server --port 4750"
        )
    if unit_path().exists() and _is("active"):
        return (
            f"Donna is already running in the background at http://localhost:{port}.\n"
            "To run it here instead, first: donna-server stop"
        )
    return (
        f"Donna is already running at http://localhost:{port}, started from a terminal.\n"
        "Press Ctrl-C there to stop it."
    )


def get_site(server: ServerSettings) -> None:
    """The first time, get the web UI. Donna also works without it."""
    if server.own_site or server.site.is_dir():
        return
    print("Getting the web UI...")
    try:
        fetch(server.site)
    except (SiteError, OSError) as error:
        print(f"{error}\nDonna works without it. To try again: donna-server web")


def web(server: ServerSettings) -> None:
    if server.own_site:
        sys.exit(f"DONNA_SITE is set, so I leave {server.site} to you.")
    try:
        fetch(server.site)
    except SiteError as error:
        sys.exit(str(error))
    print(f"The web UI is up to date: http://localhost:{server.port}")


def install(port: int) -> None:
    _free_the_port(port)
    command = shutil.which("donna-server") or str(Path(sys.argv[0]).resolve())
    path = unit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # % starts a code in unit files.
    path.write_text(UNIT.format(command=command.replace("%", "%%")))
    _systemctl("daemon-reload")
    _systemctl("enable", NAME)
    _systemctl("restart", NAME)
    _wait_until_up(port)
    print(f"Donna is running at http://localhost:{port}, and will start when you log in.")
    print("To see how it's doing: donna-server status")
    if name := tailnet_name():
        print(f"\nTo reach it from your phone at https://{name}, run this once:")
        print(f"  tailscale serve --bg --https=443 localhost:{port}")


def uninstall(port: int) -> None:
    _needs_install()
    _systemctl("disable", "--now", NAME)
    unit_path().unlink(missing_ok=True)
    _systemctl("daemon-reload")
    print("Donna no longer runs in the background. Your calendar is still there.")


def start(port: int) -> None:
    _needs_install()
    if _is("active") and answers(port):
        print(f"Donna is already running at http://localhost:{port}.")
        return
    _free_the_port(port)
    _systemctl("start", NAME)
    _wait_until_up(port)
    print(f"Donna is running at http://localhost:{port}.")


def restart(port: int) -> None:
    _needs_install()
    _free_the_port(port)
    _systemctl("restart", NAME)
    _wait_until_up(port)
    print(f"Donna started again at http://localhost:{port}.")


def stop(port: int) -> None:
    was_active = unit_path().exists() and _is("active")
    if unit_path().exists():
        _systemctl("stop", NAME)
    if answers(port):
        sys.exit("Donna is still running, started from a terminal. Press Ctrl-C there to stop it.")
    if not was_active:
        print("Donna wasn't running.")
        return
    print("Donna stopped. To start it again: donna-server start")


def status(port: int) -> None:
    running, installed = answers(port), unit_path().exists()
    if running:
        how = "in the background" if installed and _is("active") else "from a terminal"
        state = f"running {how} at http://localhost:{port}"
    else:
        state = "not running. Start it with: donna-server " + ("start" if installed else "install")
    login = "yes" if installed and _is("enabled") else "no. Turn it on with: donna-server install"
    credentials = load_credentials()
    print(f"Donna        {state}")
    print(f"At login     {login}")
    print(f"clef-flash   {_clef(credentials.ollama_url, credentials.clef_model)}")
    key = "key set" if credentials.llm_key else "no key. Add DONNA_LLM_API_KEY to .env"
    print(f"Cloud model  {credentials.llm_model}, {key}")
    print(f"Calendar     {database_path()}")
    if name := tailnet_name():
        print(f"Tailnet      {name}")
    if not running:
        sys.exit(1)


def _clef(url: str, model: str) -> str:
    try:
        reply = httpx.get(f"{url}/v1/models", timeout=5, trust_env=False)
        if reply.status_code == 503:  # llama-server, just started
            return "still loading"
        found = {one["id"]: one for one in reply.raise_for_status().json()["data"] or ()}
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError):
        return f"can't reach it at {url}. Is Ollama or llama-server running?"
    if model in found or f"{model}:latest" in found:
        return "ready"
    for name, one in found.items():
        if one.get("owned_by") == "llamacpp":  # runs one model, whatever its name
            decides = "decisions" in one.get("architecture", {}).get("output_modalities", [])
            if decides:
                return "ready, in llama-server"
            return f"llama-server runs {Path(name).name}, which can't do this, or needs an update"
    return f"not downloaded. Run: ollama pull {model}"


def logs(follow: bool) -> None:
    words = ["journalctl", "--user", "-u", NAME, "-n", "50", "--no-pager"]
    with contextlib.suppress(KeyboardInterrupt):
        subprocess.run([*words, "-f"] if follow else words, check=True)


class Server(uvicorn.Server):
    async def shutdown(self, sockets=None) -> None:
        await self.config.app.state.changes.close()
        await super().shutdown(sockets)


BACKGROUND = {
    "install": install,
    "uninstall": uninstall,
    "start": start,
    "stop": stop,
    "restart": restart,
    "status": status,
}


def main() -> None:
    words = sys.argv[1:]
    if words in (["--help"], ["-h"], ["help"]):
        print(HELP)
        return
    try:
        server = load_server()
        match words:
            case ["web"]:
                web(server)
            case [name] if name in BACKGROUND:
                if name in ("install", "start", "restart"):
                    get_site(server)
                BACKGROUND[name](server.port)
            case ["logs", *flags] if flags in ([], ["-f"]):
                logs(follow=bool(flags))
            case _:
                serve(server, *_read_flags(words, server.port))
    except (ConfigError, OSError) as error:
        sys.exit(str(error))
    except subprocess.CalledProcessError as error:
        sys.exit(f"That didn't work: {error}")


def _read_flags(words: list[str], port: int) -> tuple[int, bool]:
    """The port and whether to show every step, for running in this terminal."""
    dev, words = "--dev" in words, [word for word in words if word != "--dev"]
    match words:
        case []:
            return port, dev
        case ["--port", number] if number.isdecimal() and 1024 <= int(number) <= 65535:
            return int(number), dev
        case ["--port", *_]:
            sys.exit("--port needs a number from 1024 to 65535.")
    print(f"I don't know: {' '.join(words)}\n\n{HELP}", file=sys.stderr)
    sys.exit(2)


def serve(server: ServerSettings, port: int, dev: bool) -> None:
    if _in_use(port):
        sys.exit(_taken(port))
    logging.basicConfig(level=logging.WARNING, format="%(name)s: %(message)s")
    logging.getLogger("donna").setLevel(logging.DEBUG)  # for clients that ask to see the steps
    logging.getLogger().handlers[0].setLevel(logging.DEBUG if dev else logging.WARNING)
    hosts = set(server.hosts)
    if name := tailnet_name():
        hosts.add(name)
    print(f"Starting Donna at http://localhost:{port}", flush=True)
    config = uvicorn.Config(
        create_app(Desk(), hosts, server.site),
        host="127.0.0.1",
        port=port,
        log_level="warning",
        timeout_graceful_shutdown=5,
    )
    running = Server(config)
    running.run()
    if not running.started:
        sys.exit(1)  # the reason has been printed
