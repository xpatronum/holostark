"""A dedicated loopback client for the native workspace. No access to tasks or messages."""

from __future__ import annotations

import re
from typing import Any, Literal, Self

import httpx

from .privacy import public_key, public_metadata

DEFAULT_PORT = 8097
_ACTIVITY_FIELDS = {
    "run",
    "execution",
    "agent",
    "parent",
    "task_id",
    "title",
    "role",
    "model",
    "seq",
    "ts",
    "state",
    "kind",
    "text",
    "usage",
}
# Keep raw arguments, outputs and other importer-only fields off the wire.
_TRACE_FIELDS = {
    "tool.start": {"tool", "label"},
    "tool.result": {"outcome", "duration_ms", "exit_code", "label"},
    "agent.link": {"relation", "target", "target_execution"},
    "patch.end": {"outcome", "files", "hidden_files"},
    "model.usage": {"usage", "model"},
    "context.compacted": set(),
}
_KEY_FIELDS = {"run", "execution", "agent", "parent", "task_id", "span_id", "tool", "target", "target_execution"}
_USAGE_FIELDS = {"input_tokens", "output_tokens", "cached_input_tokens", "reasoning_output_tokens"}


def _check_fields(data: dict, fields: set[str]) -> None:
    if data.keys() - fields:
        raise ValueError("Unexpected telemetry fields")
    for key, value in data.items():
        if key in _KEY_FIELDS:
            public_key(value)
        elif key == "usage":
            if (
                not isinstance(value, dict)
                or value.keys() - _USAGE_FIELDS
                or any(type(n) is not int for n in value.values())
            ):
                raise ValueError("Unexpected usage fields")
        elif key == "files":
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise ValueError("Unexpected file metadata")
            for filename in value:
                public_metadata(filename)
        elif type(value) not in (str, int):
            raise ValueError("Expected scalar metadata")
        elif isinstance(value, str) and key != "text":
            public_metadata(value)


class HoloStarkBoard:
    """Open one session with 'async with'. The server validates channel membership on write."""

    def __init__(self, port: int = DEFAULT_PORT, *, transport: httpx.AsyncBaseTransport | None = None):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("Invalid console port")
        origin = f"http://127.0.0.1:{port}"
        self._client = httpx.AsyncClient(
            base_url=origin, headers={"Origin": origin}, timeout=8, trust_env=False,
            follow_redirects=False, transport=transport
        )

    async def __aenter__(self) -> Self:
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *exc) -> None:
        await self._client.aclose()

    async def _authorize(self) -> None:
        page = await self._client.get("/")
        token = re.search(r'name="voice-token" content="([^"]+)"', page.raise_for_status().text)
        if not token:
            raise RuntimeError("Not a HoloStark session")
        self._client.headers["x-voice-token"] = token[1]

    async def _telemetry(self, endpoint: Literal["activity", "traces"], data: dict[str, Any]) -> Any:
        connected = "x-voice-token" in self._client.headers
        if not connected:
            await self._authorize()
        path = f"/api/workspace/{endpoint}"
        response = await self._client.post(path, json=data)
        if connected and response.status_code == 403:
            # The console rotates its token on restart. Replay a rejected write once.
            await self._authorize()
            response = await self._client.post(path, json=data)
        return response.raise_for_status().json()

    async def activity(self, data: dict[str, Any]) -> None:
        """Send an idempotent event. A producer may checkpoint only after this succeeds."""
        _check_fields(data, _ACTIVITY_FIELDS)
        receipt = await self._telemetry("activity", data)
        if (
            not isinstance(receipt, dict)
            or any(receipt.get(key) != data[key] for key in ("run", "execution", "agent"))
            or type(receipt.get("seq")) is not int
            or receipt["seq"] < data["seq"]
        ):
            raise RuntimeError("Activity receipt does not match the execution")

    async def trace(self, run: str, execution: str, events: list[dict[str, Any]]) -> None:
        """Send one batch of public events. Retry with the original span IDs and timestamps."""
        public_key(run)
        public_key(execution)
        count = len(events)
        if not 1 <= count <= 128:
            raise ValueError("A trace batch must contain 1 to 128 events")
        for event in events:
            fields = _TRACE_FIELDS.get(event.get("kind", ""))
            if fields is None:
                raise ValueError("Unexpected trace kind")
            _check_fields(event, {"kind", "span_id", "ts"} | fields)
        receipt = await self._telemetry("traces", {"run": run, "execution": execution, "events": events})
        if (
            not isinstance(receipt, dict)
            or receipt.get("run") != run
            or receipt.get("execution") != execution
            or type(receipt.get("accepted")) is not int
            or receipt["accepted"] != count
            or type(receipt.get("inserted")) is not int
            or not 0 <= receipt["inserted"] <= count
        ):
            raise RuntimeError("Trace receipt does not match the batch")
