"""The HTTP side. It only listens on this PC, and Tailscale brings in the user's other devices."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from ..config import ConfigError
from ..extract import CloudError
from ..store import ConflictError
from .desk import SOUNDS, Desk
from .wire import BadRequest

log = logging.getLogger(__name__)

MAX_BODY = 1_000_000
MAX_SOUND = 25_000_000
LOOK_EVERY = 1  # seconds between looks for changes, which another process could also make
UPKEEP_EVERY = 30
KEEP_ALIVE = 15


class Guard:
    """Turns away requests that a web page elsewhere made, or that came in by another name.

    There is no password, so without this any site open in the browser could read the calendar.
    """

    def __init__(self, app, hosts: set[str]):
        self.app = app
        self.hosts = {"localhost", "127.0.0.1", "[::1]", *(h.lower() for h in hosts)}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
        host = headers.get("host", "").lower()
        name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
        origin = headers.get("origin")
        problem = None
        if name not in self.hosts:
            problem = (
                f"Donna doesn't go by {name or 'no name'}. Add it to DONNA_HOSTS if it's yours."
            )
        elif origin is not None and urlsplit(origin).netloc.lower() != host:
            problem = "Donna doesn't take requests from other sites."
        elif headers.get("sec-fetch-site") in ("cross-site", "same-site"):
            if not (scope["method"] == "GET" and headers.get("sec-fetch-mode") == "navigate"):
                problem = "Donna doesn't take requests from other sites."
        if problem:
            await JSONResponse({"error": problem}, 403)(scope, receive, send)
            return
        await self.app(scope, receive, send)


class Site(StaticFiles):
    """The web UI. Files named after their contents can be kept, and the rest is asked for anew."""

    async def check_config(self) -> None:
        pass  # a missing folder is no mistake here, only a missing page

    async def get_response(self, path: str, scope) -> Response:
        if path in ("", ".") and not (Path(self.directory) / "index.html").exists():
            return PlainTextResponse("Donna is running. For the web UI, run: donna-server web\n")
        reply = await super().get_response(path, scope)
        kept = path.startswith("assets/")
        reply.headers["Cache-Control"] = (
            "public, max-age=31536000, immutable" if kept else "no-cache"
        )
        return reply


class Changes:
    """Tells everyone who is listening when the calendar changes."""

    def __init__(self, path):
        self.path = path
        self.version = None
        self.woken = asyncio.Condition()
        self.closing = False

    def _look(self) -> int | None:
        # Runs on the event loop, so it gives up rather than wait for a save to finish.
        try:
            db = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=0)
            with contextlib.closing(db):
                return db.execute("SELECT COALESCE(MAX(id), 0) FROM log").fetchone()[0]
        except sqlite3.Error:
            return self.version

    async def watch(self) -> None:
        while True:
            if (found := self._look()) != self.version:
                async with self.woken:
                    self.version = found
                    self.woken.notify_all()
            await asyncio.sleep(LOOK_EVERY)

    async def close(self) -> None:
        """Let the listeners go, or the server would wait for them when it stops."""
        async with self.woken:
            self.closing = True
            self.woken.notify_all()

    async def stream(self):
        told = object()
        while not self.closing:
            if self.version != told and self.version is not None:
                told = self.version
                yield f"event: plan\ndata: {json.dumps({'version': told})}\n\n"
                continue
            try:
                async with asyncio.timeout(KEEP_ALIVE):
                    async with self.woken:
                        await self.woken.wait()
            except TimeoutError:
                yield ": still here\n\n"


async def _body(request: Request, limit: int) -> bytes:
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > limit:
            raise BadRequest("that's too large")
    return bytes(data)


async def _json(request: Request):
    kind = request.headers.get("content-type", "").split(";")[0].strip()
    if kind != "application/json":
        raise BadRequest("send JSON, with content-type application/json")
    try:
        return json.loads(await _body(request, MAX_BODY))
    except ValueError:
        raise BadRequest("that isn't JSON") from None


def create_app(desk: Desk, hosts: set[str] = frozenset(), site: Path | None = None) -> Starlette:
    changes = Changes(desk.path)

    async def plan(request: Request) -> Response:
        query = request.query_params
        try:
            first = date.fromisoformat(query["from"]) if "from" in query else None
            count = int(query.get("days", 1))
        except ValueError:
            raise BadRequest("from should be a date, and days a number") from None
        return JSONResponse(await run_in_threadpool(desk.plan, first, count))

    async def now(request: Request) -> Response:
        return JSONResponse(await run_in_threadpool(desk.current))

    async def tasks(request: Request) -> Response:
        every = request.query_params.get("every") in ("1", "true")
        return JSONResponse(await run_in_threadpool(desk.tasks, every))

    async def task(request: Request) -> Response:
        found = await run_in_threadpool(desk.task, request.path_params["id"])
        return JSONResponse(found or {"error": "no such task"}, 200 if found else 404)

    def post(work):
        async def endpoint(request: Request) -> Response:
            return JSONResponse(await run_in_threadpool(work, await _json(request)))

        return endpoint

    async def hear(request: Request) -> Response:
        kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if kind not in SOUNDS:
            raise BadRequest(f"send a recording as one of: {', '.join(SOUNDS)}")
        audio = await _body(request, MAX_SOUND)
        if not audio:
            raise BadRequest("the recording is empty")
        return JSONResponse(await run_in_threadpool(desk.hear, audio, kind))

    async def events(request: Request) -> Response:
        headers = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
        return StreamingResponse(changes.stream(), media_type="text/event-stream", headers=headers)

    async def hello(request: Request) -> Response:
        return PlainTextResponse("Donna is running.\n")

    async def upkeep() -> None:
        """Mark finished work as done as it happens, so listeners hear about it."""
        while True:
            try:
                await run_in_threadpool(desk.plan)
            except Exception:
                log.exception("upkeep failed")
            await asyncio.sleep(UPKEEP_EVERY)

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette):
        jobs = [asyncio.create_task(changes.watch()), asyncio.create_task(upkeep())]
        try:
            yield
        finally:
            for job in jobs:
                job.cancel()

    def refuse(status: int):
        async def handler(request: Request, error: Exception) -> Response:
            return JSONResponse({"error": str(error)}, status)

        return handler

    routes = [
        Route("/api/plan", plan),
        Route("/api/now", now),
        Route("/api/tasks", tasks),
        Route("/api/tasks/{id:int}", task),
        Route("/api/events", events),
        Route("/api/do", post(desk.do), methods=["POST"]),
        Route("/api/preview", post(desk.preview), methods=["POST"]),
        Route("/api/answer", post(desk.answer), methods=["POST"]),
        Route("/api/form", post(desk.form), methods=["POST"]),
        Route("/api/stop", post(desk.stop), methods=["POST"]),
        Route("/api/hear", hear, methods=["POST"]),
    ]
    if site:
        # It may be fetched later on, while the server runs.
        files = Site(directory=site, html=True, check_dir=False)
        routes.append(Mount("/", files))
    else:
        routes.append(Route("/", hello))
    app = Starlette(
        routes=routes,
        lifespan=lifespan,
        exception_handlers={
            BadRequest: refuse(400),
            ConflictError: refuse(409),
            CloudError: refuse(502),
            ConfigError: refuse(500),
        },
    )
    app.state.changes = changes
    app.add_middleware(Guard, hosts=set(hosts))
    return app
