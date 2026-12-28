"""Read-only, on-demand observations from trusted Python adapters."""

import asyncio
import time
from concurrent.futures import Executor, ThreadPoolExecutor
from inspect import iscoroutinefunction
from typing import Annotated, Literal, Protocol, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    StringConstraints,
    ValidationError,
    model_validator,
)

from .api.schemas import Identifier

Label = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=96)
]
Timestamp = Annotated[int, Field(ge=0, le=8_640_000_000_000_000)]
ReadError = Literal["timeout", "unavailable", "stale", "invalid"]
MAX_SOURCES = 24
Integer = Annotated[StrictInt, Field(ge=-(2**53 - 1), le=2**53 - 1)]


def now_ms() -> int:
    return time.time_ns() // 1_000_000


class Contract(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        allow_inf_nan=False,
        strict=True,
        revalidate_instances="always",
    )


class Metric(Contract):
    key: Identifier
    label: Label
    value: (
        Integer | Annotated[StrictFloat, Field(ge=-(2**53 - 1), le=2**53 - 1)] | Label
    )


class Finding(Contract):
    code: Identifier
    level: Literal["owner", "warning", "error"]
    title: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
    ]


class Observation(Contract):
    """Only public summaries belong here. Supply the original time for cached data."""

    summary: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
    ]
    observed_ms: Timestamp = Field(default_factory=now_ms)
    metrics: tuple[Metric, ...] = Field(default=(), max_length=24, strict=False)
    findings: tuple[Finding, ...] = Field(default=(), max_length=16, strict=False)

    @model_validator(mode="after")
    def unique_keys(self) -> Self:
        if len({m.key for m in self.metrics}) != len(self.metrics):
            raise ValueError("Duplicate metric")
        if len({f.code for f in self.findings}) != len(self.findings):
            raise ValueError("Duplicate finding")
        return self


class IMonitor(Protocol):
    def observe(self) -> Observation:
        """Read a bounded snapshot. Do not start, resume or modify the worker."""
        ...


class Target(Contract):
    run: Identifier
    agent: Identifier
    name: Label


class MonitorReport(Target):
    checked_ms: Timestamp
    observation: Observation | None
    error: ReadError | None

    @model_validator(mode="after")
    def check_result(self) -> Self:
        if (self.error in (None, "stale")) != (self.observation is not None):
            raise ValueError("Missing or unexpected observation")
        return self


class MonitorPolicy(Contract):
    """Cache per source, with an independent freshness bound on the data itself."""

    cache_seconds: float = Field(default=30, gt=0, le=300)
    timeout_seconds: float = Field(default=2, gt=0, le=3)
    max_age_seconds: float = Field(default=300, gt=0, le=86_400)


class _Reader:
    """Share a bounded read across callers without cancelling or repeating a slow probe."""

    def __init__(
        self, target: Target, source: IMonitor, policy: MonitorPolicy, pool: Executor
    ):
        self.target = target
        self.source = source
        self.policy = policy
        self._pool = pool
        self._work: asyncio.Future[MonitorReport] | None = None
        self._refresh: asyncio.Task[MonitorReport] | None = None
        self._cache: MonitorReport | None = None
        self._expires = 0.0

    async def read(self) -> MonitorReport:
        report = self._cache
        if report is None or asyncio.get_running_loop().time() >= self._expires:
            if self._refresh is None:
                self._refresh = asyncio.create_task(self._update())
            report = await asyncio.shield(self._refresh)
        if report.observation:
            age = now_ms() - report.observation.observed_ms
            if age > self.policy.max_age_seconds * 1000 or age < 0:
                return report.model_copy(update={"error": "stale"})
        return report

    async def _update(self) -> MonitorReport:
        loop = asyncio.get_running_loop()
        try:
            # A timeout cannot stop a blocking SDK call. Discard its late return
            # and wait for it to leave the worker pool before opening a new read.
            report = None
            if self._work is None or self._work.done():
                self._work = loop.run_in_executor(self._pool, self._capture)
                done, _ = await asyncio.wait(
                    {self._work}, timeout=self.policy.timeout_seconds
                )
                if done:
                    report = self._work.result()
            if report is None:
                report = self._report(error="timeout")
            self._cache = report
            self._expires = loop.time() + self.policy.cache_seconds
            return report
        finally:
            self._refresh = None

    def _report(
        self, observation: Observation | None = None, *, error: ReadError | None = None
    ) -> MonitorReport:
        return MonitorReport(
            **self.target.model_dump(),
            checked_ms=now_ms(),
            observation=observation,
            error=error,
        )

    def _capture(self) -> MonitorReport:
        try:
            value = self.source.observe()
            if not isinstance(value, Observation) or value.observed_ms > now_ms():
                return self._report(error="invalid")
            return self._report(value)
        except ValidationError:
            return self._report(error="invalid")
        except Exception:  # noqa: BLE001 - never expose a provider exception or interrupt other sources
            return self._report(error="unavailable")


class MonitorRegistry:
    """One source per board identity. No lifecycle or command dispatch."""

    def __init__(self) -> None:
        # Each source can have only one outstanding call. Keep one lazy slot
        # per registration so a stalled group cannot starve independent probes.
        self._pool = ThreadPoolExecutor(
            max_workers=MAX_SOURCES, thread_name_prefix="monitor"
        )
        self._readers: dict[tuple[str, str], _Reader] = {}

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    def register(
        self,
        run: str,
        agent: str,
        name: str,
        source: IMonitor,
        *,
        policy: MonitorPolicy | None = None,
    ) -> None:
        target = Target(run=run, agent=agent, name=name)
        if not callable(getattr(source, "observe", None)) or iscoroutinefunction(
            source.observe
        ):
            raise TypeError("Expected an IMonitor implementation")
        if (run, agent) in self._readers:
            raise ValueError("Duplicate monitor for this run and agent")
        if len(self._readers) >= MAX_SOURCES:
            raise ValueError("Too many monitor registrations")
        self._readers[run, agent] = _Reader(
            target, source, policy or MonitorPolicy(), self._pool
        )

    async def read(
        self, run: str | None = None, agent: str | None = None
    ) -> list[MonitorReport]:
        selected = [
            reader
            for (r, a), reader in self._readers.items()
            if (run is None or r == run) and (agent is None or a == agent)
        ]
        return await asyncio.gather(*(reader.read() for reader in selected))
