"""Same-origin HoloStar UI and metadata bridge for the loopback voice server."""

import asyncio
from contextlib import suppress
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
import httpx

ASSETS = Path(__file__).resolve().parents[2] / "tools" / "holostar"
DASHBOARD = "http://127.0.0.1:8094/api/board"
STAGES = {"inspect", "design", "implement", "verify", "review", "evaluate", "done", "blocked"}


def install_board(app: FastAPI) -> None:
    """Mount under the voice server's Host/Origin checks and CSP."""
    @app.get("/board/")
    async def board_page():
        return FileResponse(ASSETS / "index.html")

    @app.get("/board/{asset}")
    async def board_asset(asset: str):
        if asset not in {"board.css", "board.js", "art.js", "mark.svg"}:
            raise HTTPException(404)
        return FileResponse(ASSETS / asset)

    @app.get("/board/api/board")
    async def snapshot(request: Request, project: str = Query("", pattern=r"^(?:[a-f0-9]{16}|windows|all)?$")):
        if request.headers.get("sec-fetch-site") not in {None, "none", "same-origin"}:
            raise HTTPException(403)
        try:
            async with asyncio.timeout(3), httpx.AsyncClient(trust_env=False, timeout=2) as client:
                response = await client.get(DASHBOARD, params={"project": project})
                response.raise_for_status()
                result = response.json()
                if not isinstance(result, dict) or result.get("store") != "RethinkDB":
                    raise ValueError("Invalid snapshot")
                return result
        except (TimeoutError, httpx.HTTPError, ValueError):
            raise HTTPException(503, "Проверьте службу HoloStar и подключение к RethinkDB.") from None


async def publish_stage(stage: str) -> bool:
    """Publish an agent milestone only when launched in a Codex thread."""
    thread = os.environ.get("CODEX_THREAD_ID")
    if stage not in STAGES or not thread:
        return False
    home = Path.home()
    try:
        process = await asyncio.create_subprocess_exec(
            str(home / ".local/bin/holostar"), stage,
            env={"HOME": str(home), "CODEX_THREAD_ID": thread},
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            return await asyncio.wait_for(process.wait(), timeout=2) == 0
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
    except OSError:
        return False


class VoiceEvents:
    """The voice server can outlive its launching Codex thread. Use its own event IDs."""

    def __init__(self):
        import uuid
        self.thread = uuid.uuid4().hex

    def __call__(self, stage):
        import time
        import uuid
        from tools.holostar.hook import publish

        inbox = Path(os.getenv("HOLOSTAR_INBOX", Path.home() / ".local/state/holostar/inbox"))
        if stage not in {"inspect", "done", "blocked", "interrupted"} or not inbox.is_dir():
            return
        record = dict(id=uuid.uuid4().hex, at=time.time_ns() // 1_000_000, source="voice",
                      event=stage, thread=self.thread)
        with suppress(OSError):
            publish(record, inbox)
