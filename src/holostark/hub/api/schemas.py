"""Public status contract shared by the CLI and the board."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Identifier = Annotated[str, StringConstraints(pattern=r"^[\w][\w.-]{0,79}$")]
EventID = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
TaskView = Literal["pending", "owned"]
# Even fully escaped 4,000-character bodies and results must fit the client's 4 MiB limit.
TASK_PAGE_SIZE = 64
ReferenceID = Annotated[int, Field(strict=True, ge=10000, lt=10**11)]


Count = Annotated[int, Field(strict=True, ge=0, le=10**12)]


class DiscoveryCounts(BaseModel):
    """Only aggregate counts cross the boundary from a discovery worker."""

    model_config = ConfigDict(extra="forbid", strict=True)
    discovered: Count
    pages: Count | None = None
    duplicates: Count | None = None
    excluded: Count | None = None
    recent: Count | None = None
    remaining: Count | None = None
    from_queue: Count | None = None
    reviewed: Count | None = None
    eligible: Count | None = None
    queued: Count | None = None


class NextStep(BaseModel):
    """Bounded numeric references for scheduled jobs."""

    model_config = ConfigDict(extra="forbid", strict=True)
    code: Identifier
    references: list[ReferenceID] = Field(max_length=200, alias="vacancies")


NextSteps = Annotated[list[NextStep], Field(max_length=48)]


class Status(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    run: Identifier
    agent: Identifier
    state: Literal["queued", "working", "blocked", "done", "stopped"]
    note: Annotated[str, StringConstraints(min_length=1, max_length=500)]
    title: Annotated[str, StringConstraints(min_length=1, max_length=140)] | None = None
    delivery_id: EventID | None = None
    if_invocation: EventID | None = None
    if_active: bool = False
    track_task: bool = False
    start_hook: Literal["codex", "hermes", "sdk"] | None = None
    scheduled: bool = False
    next_steps: NextSteps = Field(default_factory=list)

    @model_validator(mode="after")
    def check_stop(self):
        guarded_start = self.state == "working" and (self.start_hook or self.track_task or self.scheduled)
        if self.if_invocation and (self.state == "queued" or guarded_start):
            raise ValueError("An invocation guard requires progress or a terminal status")
        if self.next_steps and (not self.scheduled or self.state not in {"blocked", "done"}):
            raise ValueError("Next steps require a finished scheduled check")
        if self.start_hook and (self.state != "working" or self.scheduled):
            raise ValueError("Only a subagent start can open a hook execution")
        if self.track_task and self.scheduled:
            raise ValueError("Scheduled executions are independent of the task queue")
        if self.if_active and self.state != "stopped":
            raise ValueError("if_active is only for automatic stop events")
        if self.track_task and (self.state != "working" or not self.title):
            raise ValueError("Tracking requires a named working status")
        return self
