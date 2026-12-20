"""Hermes gateway Runs API. Tool permissions belong to the gateway profile."""
import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress
import json
import re

import httpx

from src.holostark.errors import ProviderError
from src.llm.sse import VisibleText, iter_sse
from .mask import (
    AgentEvent, AgentRequest, ApprovalRequired, IAgentHarness, StopStatus, SubagentStarted,
    TextDelta, ToolCompleted, ToolStarted, TurnCompleted,
)


_PROGRESS = {
    "tool.started": ToolStarted,
    "tool.completed": ToolCompleted,
    "subagent.start": SubagentStarted,
}


class HermesHarness(IAgentHarness):
    """Start a fresh run for each turn using HoloStark's conversation history."""

    def __init__(self, *, base_url: str, api_key: str | None = None, model: str | None = None,
                 transport: httpx.AsyncBaseTransport | None = None, stop_timeout: float = 3):
        self._url = base_url.rstrip("/") + "/runs"
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._model = model
        self._transport = transport
        self._active: tuple[httpx.AsyncClient, str] | None = None
        self._stop_timeout = stop_timeout
        self._stop_lock = asyncio.Lock()
        self._stop_status: StopStatus | None = None

    async def _stop(self, client: httpx.AsyncClient, run_id: str) -> StopStatus:
        url = f"{self._url}/{run_id}"
        response = await client.post(f"{url}/stop")
        delay = 0.1
        while True:
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict) or data.get("run_id", run_id) != run_id:
                return StopStatus.UNCONFIRMED
            status = data.get("status")
            if status not in ("stopping", "running", "queued", "waiting_for_approval"):
                return StopStatus(status)
            # Acknowledgement only. Poll the same run, never reissue a command.
            await asyncio.sleep(delay)
            response = await client.get(url)
            delay = min(delay * 2, 0.5)

    async def cancel(self) -> StopStatus | None:
        # Both the stream finalizer and the conversation can request cleanup.
        async with self._stop_lock:
            if self._active is not None:
                client, run_id = self._active
                self._active = None
                self._stop_status = StopStatus.UNCONFIRMED
                try:
                    async with asyncio.timeout(self._stop_timeout):
                        self._stop_status = await self._stop(client, run_id)
                except (httpx.HTTPError, TimeoutError, ValueError, TypeError, RecursionError):
                    # Preserve the original stream error and report uncertainty separately.
                    pass
            return self._stop_status

    async def close(self) -> None:
        await self.cancel()

    async def _start(self, client: httpx.AsyncClient, body: dict) -> str:
        try:
            created = await client.post(self._url, json=body)
        except (httpx.ReadError, httpx.ReadTimeout, httpx.RemoteProtocolError):
            # The gateway may have committed the request before the response was lost.
            self._stop_status = StopStatus.UNCONFIRMED
            raise
        created.raise_for_status()
        self._stop_status = StopStatus.UNCONFIRMED
        run_id = created.json()["run_id"]
        if not isinstance(run_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", run_id):
            raise ValueError
        self._active = client, run_id
        self._stop_status = None
        return run_id

    async def stream(self, request: AgentRequest) -> AsyncIterator[AgentEvent]:
        self._stop_status = None
        messages = request.messages
        body = {
            "instructions": messages[0]["content"],
            "conversation_history": messages[1:-1],
            "input": messages[-1]["content"],
        }
        if self._model:
            body["model"] = self._model
        try:
            async with httpx.AsyncClient(
                headers=self._headers, transport=self._transport, trust_env=False,
                timeout=httpx.Timeout(90, connect=5),
            ) as client:
                creation = asyncio.create_task(self._start(client, body))
                try:
                    try:
                        run_id = await asyncio.shield(creation)
                    except asyncio.CancelledError:
                        # The gateway may have accepted the run already. Give its ID
                        # a bounded chance to arrive so the finally block can stop it.
                        self._stop_status = StopStatus.UNCONFIRMED
                        with suppress(Exception):
                            await asyncio.wait_for(creation, timeout=self._stop_timeout)
                        raise
                    async with client.stream("GET", f"{self._url}/{run_id}/events",
                                             headers={"Accept": "text/event-stream"}) as response:
                        response.raise_for_status()
                        async for event in self._events(response, run_id):
                            yield event
                finally:
                    await self.cancel()
        except httpx.HTTPStatusError as exc:
            raise ProviderError(f"Hermes returned HTTP {exc.response.status_code}.") from None
        except (httpx.HTTPError, httpx.InvalidURL):
            raise ProviderError("Cannot reach the Hermes gateway.") from None
        except (ValueError, KeyError, TypeError, RecursionError):
            raise ProviderError("Invalid response from the Hermes gateway.") from None

    async def _events(self, response: httpx.Response, run_id: str) -> AsyncIterator[AgentEvent]:
        visible = VisibleText()
        streamed = []
        async for name, data in iter_sse(response):
            if self._active is None:
                raise ProviderError("Hermes run interrupted.")
            payload = json.loads(data)
            if not isinstance(payload, dict) or payload.get("run_id", run_id) != run_id:
                raise ValueError
            kind = payload.get("event", name)
            if kind in _PROGRESS:
                yield _PROGRESS[kind]()
            elif kind == "approval.request":
                await self.cancel()
                yield ApprovalRequired()
                raise ProviderError("Hermes requires approval. No approval was sent.")
            elif kind in ("run.failed", "run.cancelled", "run.interrupted"):
                self._active = None
                raise ProviderError("Hermes run failed or was cancelled.")
            elif kind == "replay.truncated":
                raise ProviderError("Incomplete Hermes event stream.")
            elif kind == "message.delta":
                if not isinstance(payload["delta"], str):
                    raise ValueError
                if text := visible.feed(payload["delta"]):
                    streamed.append(text)
                    yield TextDelta(text)
            elif kind == "run.completed":
                self._active = None
                output = payload.get("output", "")
                if not isinstance(output, str):
                    raise ValueError
                if output:
                    # Final output is a full snapshot. Compare only visible text.
                    final = VisibleText()
                    answer = final.feed(output) + final.finish()
                    prefix = "".join(streamed)
                    if not answer.startswith(prefix):
                        raise ProviderError("Hermes changed the streamed answer.")
                    tail = answer[len(prefix):]
                else:
                    tail = visible.finish()
                if tail:
                    yield TextDelta(tail)
                elif not streamed:
                    raise ProviderError("Hermes returned no speech.")
                yield TurnCompleted()
                return
        raise ProviderError("Hermes stream ended before completion.")
