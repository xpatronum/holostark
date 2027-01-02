"""One bounded public history per worker, shared by the runner, CLI and board."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .files import read_json, write_json

if TYPE_CHECKING:
    from .catalog import AgentSpec

HISTORY_LIMIT = 16
Timestamp = Annotated[int, Field(ge=0, le=8_640_000_000_000_000)]


class _Update(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
    state: Literal["working", "done", "blocked", "stopped"]
    note: str = Field(min_length=1, max_length=500)


class _Event(_Update):
    ts: Timestamp


class _Run(_Update):
    execution: str = Field(pattern=r"^[a-f0-9]{32}$")
    started_ms: Timestamp
    updated_ms: Timestamp

    @model_validator(mode="after")
    def check_time(self) -> Self:
        if self.updated_ms < self.started_ms:
            raise ValueError("Invalid run interval")
        return self


class _History(BaseModel):
    events: list[_Event] = Field(max_length=HISTORY_LIMIT)
    # Older agents only recorded individual events.
    runs: list[_Run] = Field(default_factory=list, max_length=HISTORY_LIMIT)


@dataclass(frozen=True)
class AgentJournal:
    spec: AgentSpec

    def read(self) -> tuple[list[dict], list[dict]]:
        path = self.spec.state_file("history.json")
        if not path.exists():
            return [], []
        # Sixteen events plus sixteen run summaries can exceed 64 KiB in UTF-8.
        data = read_json(path, max_kib=128)
        if (data.get("run"), data.get("agent")) != (self.spec.run, self.spec.agent):
            return [], []
        try:
            snapshot = _History.model_validate(data).model_dump()
        except ValidationError:
            raise ValueError("Invalid agent history") from None
        return snapshot["events"], snapshot["runs"]

    def record(self, execution: str, state: str, note: str, *, start: bool) -> dict:
        if start:
            self.spec.require_current()
        events, runs = self.read()
        now = time.time_ns() // 1_000_000
        if start:
            runs.insert(0, {"execution": execution, "started_ms": now, "updated_ms": now})
        elif not runs or runs[0]["execution"] != execution or runs[0]["state"] != "working":
            # A pass may finish after a manifest edit, but only under its own ID.
            raise ValueError("Worker no longer owns this execution")
        runs[0].update(state=state, note=note, updated_ms=max(now, runs[0]["updated_ms"]))
        events.insert(0, {"state": state, "note": note, "ts": now})
        identity = {"agent": self.spec.agent, "run": self.spec.run}
        write_json(
            self.spec.state_file("history.json"),
            {**identity, "events": events[:HISTORY_LIMIT], "runs": runs[:HISTORY_LIMIT]},
        )
        receipt = {"start_hook": "sdk", "delivery_id": execution} if start else {"if_invocation": execution}
        return {**identity, **receipt, "title": self.spec.title, "state": state, "note": note}
