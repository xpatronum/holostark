"""Serve the local board, agent status API and Server-Sent Events."""

import asyncio
import json
from contextlib import asynccontextmanager, suppress

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from src.holostark.errors import Conflict, ProviderError
from src.holostark.hub.api import executions, posts, projects, tasks
from src.holostark.hub.api.schemas import Identifier, Status
from src.holostark.hub.settings import Settings
from src.holostark.hub.storing.projects import Selection, Workspace
from src.holostark.hub.storing.rethink import DB_ERRORS, RethinkStore
from src.holostark.workspace import activity_routes

from ..cli import ERRORS, HookOutbox
from ..extension import agents, monitors, plugin

HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; object-src 'none'",
}


async def snapshot(store: RethinkStore, run: str | None):
    board = await store.read(run)
    await plugin().decorate(board)
    return board


async def workspace_snapshot(store, selection: Selection):
    board = await Workspace(store).read(selection)
    await plugin().decorate(board)
    return board


async def stream(store: RethinkStore, run: str | None, selection: Selection | None = None):
    """Coalesce bursts. A slow client never accumulates an unbounded queue."""
    while store.ready:
        changed = store.changed
        try:
            board = await workspace_snapshot(store, selection) if selection else await snapshot(store, run)
        except DB_ERRORS:
            return
        yield "data: " + json.dumps(board, ensure_ascii=False, separators=(",", ":")) + "\n\n"
        while not changed.is_set():
            try:
                active = bool(plugin().profiles)
                await asyncio.wait_for(changed.wait(), timeout=2 if active else 15)
            except TimeoutError:
                # The Mac releases its activity marker after the final database update.
                if await plugin().changed(board):
                    break
                yield ": keep-alive\n\n"


async def retry_events(store):
    outbox = HookOutbox()
    while True:
        if store.ready:
            with suppress(*ERRORS):
                await asyncio.to_thread(outbox.flush)
        await asyncio.sleep(2)


def create_app(store: RethinkStore) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app):
        watcher = asyncio.create_task(store.watch(), name="rethinkdb-changefeed")
        delivery = asyncio.create_task(retry_events(store), name="workspace-retry")
        try:
            yield
        finally:
            observations.close()
            delivery.cancel()
            watcher.cancel()
            await asyncio.gather(delivery, watcher, return_exceptions=True)

    app = FastAPI(
        title="HoloStark workspace", openapi_url=None, lifespan=lifespan, docs_url=None, redoc_url=None
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "api"])

    def require_ready():
        if not store.ready:
            raise HTTPException(503, "Waiting for RethinkDB changefeed")

    def require_local_write(request: Request):
        if request.method != "POST":
            return
        origin = request.headers.get("origin")
        if origin is not None and origin != f"http://{request.headers['host']}":
            raise HTTPException(403, "Cross-origin writes are disabled")
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "Only application/json is supported")
        require_ready()

    async def unavailable(request: Request, exc: Exception):
        return JSONResponse({"detail": "RethinkDB недоступна"}, status_code=503)

    for error in DB_ERRORS:
        app.add_exception_handler(error, unavailable)

    @app.exception_handler(ProviderError)
    async def journal_error(request: Request, exc: ProviderError):
        return JSONResponse({"detail": str(exc)}, status_code=409 if isinstance(exc, Conflict) else 503)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        # Do not echo raw messages, charts or invalid floating point values.
        error = exc.errors()[0]
        field = ".".join(map(str, error["loc"][1:]))
        detail = (field + " · " if field else "") + error["msg"].removeprefix("Value error, ")
        return JSONResponse({"detail": detail}, status_code=422)

    # Resolve trusted instances once, before concurrent requests can access their controls.
    agents()
    observations = monitors()
    routers = [
        tasks.router(store),
        posts.router(store),
        projects.router(store),
        executions.router(store, plugin().execution_type(executions.Execution)),
        *plugin().routes(store),
    ]
    for router in routers:
        app.include_router(router, dependencies=[Depends(require_ready), Depends(require_local_write)])
    app.include_router(activity_routes(lambda: store), prefix="/api",
                       dependencies=[Depends(require_ready), Depends(require_local_write)])

    @app.get("/api/monitors")
    async def monitor_reports(
        request: Request, run: Identifier | None = None, agent: Identifier | None = None
    ):
        # Keep diagnostics available when a database outage is the incident.
        origin = request.headers.get("origin")
        if origin is not None and origin != f"http://{request.headers['host']}":
            raise HTTPException(403, "Cross-origin reads are disabled")
        reports = await observations.read(run, agent)
        return JSONResponse([report.model_dump(mode="json") for report in reports], headers=HEADERS)

    @app.get("/livez")
    async def live():
        return {"alive": True}

    @app.get("/readyz")
    async def ready():
        require_ready()
        return {"ready": True, "changefeed": "connected"}

    @app.post("/api/status", dependencies=[Depends(require_local_write)])
    async def update(status: Status):
        return {"updated": await store.write(status)}

    @app.get("/api/board")
    async def board(run: Identifier | None = None):
        require_ready()
        try:
            return JSONResponse(await snapshot(store, run), headers=HEADERS)
        except DB_ERRORS as exc:
            raise HTTPException(503, "Board unavailable") from exc

    @app.get("/api/workspace/stream")
    async def workspace_events(run: Identifier | None = None, project: Identifier | None = None):
        require_ready()
        return StreamingResponse(
            stream(store, run, Selection(run, project)),
            media_type="text/event-stream",
            headers={**HEADERS, "X-Accel-Buffering": "no"},
        )

    @app.get("/api/stream")
    async def events(run: Identifier | None = None):
        require_ready()
        return StreamingResponse(
            stream(store, run), media_type="text/event-stream", headers={**HEADERS, "X-Accel-Buffering": "no"}
        )

    return app


app = create_app(RethinkStore(Settings.from_env()))
