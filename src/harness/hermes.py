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
    AgentEvent, AgentRequest, ApprovalRequired, IAgentHarness, SubagentStarted,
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
                 transport: httpx.AsyncBaseTransport | None = None):
        self._url = base_url.rstrip("/") + "/runs"
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._model = model
        self._transport = transport
        self._active: tuple[httpx.AsyncClient, str] | None = None

    async def cancel(self) -> None:
        if self._active is None:
            return
        client, run_id = self._active
        self._active = None
        try:
            # Disconnecting SSE only detaches a viewer. Explicitly interrupt the agent.
            async with asyncio.timeout(3):
                await client.post(f"{self._url}/{run_id}/stop")
        except (httpx.HTTPError, TimeoutError):
            # Cleanup must not mask cancellation or a stream failure.
            pass

    async def close(self) -> None:
        await self.cancel()

    async def _start(self, client: httpx.AsyncClient, body: dict) -> str:
        created = await client.post(self._url, json=body)
        created.raise_for_status()
        run_id = created.json()["run_id"]
        if not isinstance(run_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", run_id):
            raise ValueError
        self._active = client, run_id
        return run_id

    async def stream(self, request: AgentRequest) -> AsyncIterator[AgentEvent]:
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
                        with suppress(Exception):
                            await asyncio.wait_for(creation, timeout=3)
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
        streamed = False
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
            elif kind in ("message.delta", "run.completed"):
                complete = kind == "run.completed"
                if complete:
                    self._active = None
                    # Some providers send only output. Never repeat streamed speech.
                    delta = "" if streamed else payload.get("output", "")
                else:
                    delta = payload["delta"]
                if not isinstance(delta, str):
                    raise ValueError
                text = visible.feed(delta)
                if complete:
                    text += visible.finish()
                if text:
                    streamed = True
                    yield TextDelta(text)
                if complete:
                    if not streamed:
                        raise ProviderError("Hermes returned no speech.")
                    yield TurnCompleted()
                    return
        raise ProviderError("Hermes stream ended before completion.")
