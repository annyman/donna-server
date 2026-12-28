"""Runs the real server with stand-ins for the models and the clock.

For the tests of donna-cli and donna-web, which give a folder for calendars, and maybe one with a
web UI. The first line it prints is its port. POST /rig
changes the stand-ins: now, clef, items, slow, reset.
"""

import logging
import socket
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx
import uvicorn
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from test_app import CREDENTIALS, Rig

from donna.config import Settings
from donna.server.desk import Desk
from donna.server.web import create_app

calendars = Path(sys.argv[1])
site = Path(sys.argv[2]) if len(sys.argv) > 2 else None
rig, slow, count = Rig(), 0, 0


def ollama(request):
    time.sleep(slow)
    return rig._ollama(request)


def cloud(request):
    if request.url.path.endswith("/audio/transcriptions"):
        return httpx.Response(200, json={"text": "read for an hour"})
    return rig._cloud(request)


desk = Desk(
    calendars / "0.db",
    clock=lambda: rig.now,
    settings=Settings,
    credentials=lambda: CREDENTIALS,
    ollama=httpx.Client(transport=httpx.MockTransport(ollama)),
    cloud=httpx.Client(transport=httpx.MockTransport(cloud)),
)


async def change(request: Request):
    global rig, slow, count
    body = await request.json()
    if body.get("reset"):
        count += 1
        rig, slow, desk.path = Rig(), 0, calendars / f"{count}.db"
        app.state.changes.path, app.state.changes.version = desk.path, None
    if "now" in body:
        rig.now = datetime.fromisoformat(body["now"])
    slow = body.get("slow", slow)
    for name in ("clef", "items"):
        if name in body:
            value = body[name]
            if name == "clef" and value:  # JSON has no tuples
                value = {k: tuple(v) if isinstance(v, list) else v for k, v in value.items()}
            setattr(rig, name, value)
    return JSONResponse({})


app = create_app(desk, site=site)
app.router.routes.insert(0, Route("/rig", change, methods=["POST"]))
logging.getLogger("donna").setLevel(logging.DEBUG)
listener = socket.create_server(("127.0.0.1", 0))
print(listener.getsockname()[1], flush=True)
uvicorn.Server(uvicorn.Config(app, log_level="warning")).run([listener])
