"""Application-owned jobs. A status event from another client never grants control."""

import asyncio
import logging
from collections.abc import Callable
from contextlib import aclosing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from pydantic import Field

from src.harness.mask import (
    AgentRequest,
    ApprovalRequired,
    IAgentHarness,
    StopStatus,
    TextDelta,
    TurnCompleted,
)

from .board import HoloStarClient
from .config import ControlId, DelegationSettings, Settings
from .errors import Conflict, ProviderError


class Assignment(Settings):
    provider: ControlId
    title: str = Field(max_length=80)
    task: str = Field(max_length=4000)


class Followup(Settings):
    message: str = Field(max_length=4000)


class IAgentRuntime(Protocol):
    """The owner decides which operations each target supports."""

    async def spawn(self, assignment: Assignment) -> dict: ...
    async def stop(self, key: str) -> dict: ...
    async def resume(self, key: str) -> dict: ...
    async def send(self, key: str, message: Followup) -> dict: ...
    async def status(self, key: str) -> dict: ...
    async def list(self) -> list[dict]: ...


class IAgentRegistry(Protocol):
    async def publish(self, job: "Job", state: str, note: str) -> None: ...
    async def report(self, job: "Job", text: str) -> None: ...


class WorkspaceRegistry(HoloStarClient):
    async def publish(self, job, state, note):
        payload = {
            "run": job.run,
            "agent": job.key,
            "title": job.assignment.title,
            "state": state,
            "note": note,
            "delivery_id": uuid4().hex,
        }
        if state == "working":
            payload["start_hook"] = job.assignment.provider
            job.invocation = payload["delivery_id"]
        else:
            payload["if_invocation"] = job.invocation
        try:
            await self._deliver(payload)
        except (ProviderError, asyncio.CancelledError):
            # A timeout may happen after the transaction committed. Never queue
            # a new start. Close only the matching invocation if it exists.
            if state == "working":
                payload.pop("start_hook")
                payload.update(
                    state="blocked",
                    note="Запуск не подтверждён.",
                    if_invocation=job.invocation,
                    delivery_id=uuid4().hex,
                )
            if self._socket:
                from .hub.cli import HookOutbox

                try:
                    await asyncio.to_thread(HookOutbox(Path(self._socket)).enqueue, payload)
                except OSError:
                    logging.getLogger(__name__).warning("Could not buffer status for %s", job.key)
            raise

    async def _deliver(self, payload):
        # The workspace deduplicates delivery_id in the same atomic card update.
        for attempt in range(2):
            try:
                reply = await self.request_json("status", payload)
                if type(reply.get("updated")) is not bool:
                    raise ProviderError("Статус агента не подтверждён.")
                return
            except ProviderError:
                if attempt:
                    raise
                await asyncio.sleep(0.2)

    async def report(self, job, text):
        result = await self.request_json(
            "posts",
            {
                "run": job.run,
                "agent": job.key,
                "kind": "report",
                "author": job.assignment.provider,
                "title": job.assignment.title,
                "text": text,
            },
        )
        if not result.get("id"):
            raise ProviderError("Отчёт не подтверждён.")


@dataclass
class Job:
    run: str
    assignment: Assignment
    key: str = field(default_factory=lambda: "job-" + uuid4().hex)
    history: list[dict] = field(default_factory=list)
    state: str = "starting"
    task: asyncio.Task | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    confirmed: bool = True
    resumable: bool = True
    pending: str = ""
    invocation: str = ""

    def describe(self):
        actions = ["stop"] if self.state == "running" else []
        if self.state in ("stopped", "done", "failed") and self.resumable:
            actions = ["start", "send"]
        return {
            "id": self.key,
            "run": self.run,
            "agent": self.key,
            "type": "delegate",
            "name": self.assignment.title,
            "provider": self.assignment.provider,
            "state": self.state,
            "actions": actions,
            "synced": self.confirmed,
        }


class HarnessRuntime(IAgentRuntime):
    """One bounded pool for voice and screen jobs. Each turn gets an isolated harness."""

    def __init__(
        self,
        policy: DelegationSettings,
        registry: IAgentRegistry,
        factories: dict[str, Callable[[], IAgentHarness]],
    ):
        self.policy = policy
        self.registry = registry
        self.factories = factories
        self.jobs: dict[str, Job] = {}
        self.closing = False

    def _check(self):
        if (
            self.closing
            or sum(j.state in ("starting", "running", "stopping") for j in self.jobs.values())
            >= self.policy.limit
        ):
            raise Conflict("Нет свободного места для агента. Дождитесь завершения работы.")

    def _job(self, key: str) -> Job:
        if key not in self.jobs:
            raise ProviderError("Этот агент не управляется консолью.")
        return self.jobs[key]

    async def spawn(self, assignment):
        if assignment.provider not in self.factories:
            raise ProviderError("Неизвестный исполнитель.")
        self._check()
        # Reserve a slot before any await. The workspace holds the longer history.
        if len(self.jobs) >= 48:
            old = next(
                (k for k, j in self.jobs.items() if not j.lock.locked() and j.task and j.task.done()), None
            )
            if old is None:
                raise Conflict("Агенты ещё заняты.")
            del self.jobs[old]
        job = Job(self.policy.run, assignment)
        self.jobs[job.key] = job
        try:
            async with job.lock:
                return await self._start(job, assignment.task)
        except BaseException:
            self.jobs.pop(job.key, None)
            raise

    async def _start(self, job, text):
        previous = job.state
        job.state = "starting"
        try:
            await self.registry.publish(job, "working", "Получил задание.")
            if self.closing:
                await self.registry.publish(job, "stopped", "Консоль закрывается.")
                raise Conflict("Консоль закрывается.")
        except BaseException:
            job.state = previous
            raise
        job.state = "running"
        job.pending = text
        job.confirmed = True
        ready = asyncio.Event()
        job.task = asyncio.create_task(self._run(job, ready), name=job.key)
        # Ensure cancellation can always enter the worker's cleanup path.
        try:
            await ready.wait()
        except asyncio.CancelledError:
            job.task.cancel()
            await asyncio.gather(job.task, return_exceptions=True)
            raise
        return job.describe()

    async def _answer(self, harness, job):
        messages = [
            {"role": "system", "content": self.policy.instructions},
            *job.history,
            {"role": "user", "content": job.pending},
        ]
        parts = []
        size = 0
        complete = False
        async with aclosing(harness.stream(AgentRequest(messages))) as stream:
            async for event in stream:
                if complete or isinstance(event, ApprovalRequired):
                    raise ProviderError("Исполнитель запросил недоступное действие.")
                if isinstance(event, TextDelta):
                    size += len(event.text)
                    if size > 8000:
                        raise ProviderError("Отчёт слишком длинный.")
                    parts.append(event.text)
                elif isinstance(event, TurnCompleted):
                    complete = True
        text = "".join(parts).strip()
        if not complete or not text:
            raise ProviderError("Ответ не завершён.")
        return text

    async def _run(self, job, ready):
        ready.set()
        harness = None
        state, note = "blocked", "Не удалось завершить задание."
        try:
            harness = self.factories[job.assignment.provider]()
            async with asyncio.timeout(self.policy.timeout):
                text = await self._answer(harness, job)
            job.state = "stopping"
            await self.registry.report(job, text)
            job.history = [
                *job.history,
                {"role": "user", "content": job.pending},
                {"role": "assistant", "content": text},
            ][-8:]
            job.pending = ""
            state, note = "done", "Результат сохранён в отчётах агента."
        except asyncio.CancelledError:
            state, note = "stopped", "Остановлен пользователем."
        except TimeoutError:
            note = "Задание превысило лимит времени."
        except Exception as error:  # noqa: BLE001 - isolate third-party harnesses
            logging.getLogger(__name__).warning("Agent %s failed (%s)", job.key, type(error).__name__)
        finally:
            job.state = "stopping"
            if harness:
                try:
                    if state != "done" and await harness.cancel() == StopStatus.UNCONFIRMED:
                        job.resumable = False
                    await harness.close()
                except Exception as error:  # noqa: BLE001 - preserve uncertainty
                    logging.getLogger(__name__).warning("Agent cleanup failed (%s)", type(error).__name__)
                    job.resumable = False
            if not job.resumable:
                state, note = "blocked", "Остановка не подтверждена. Проверьте исполнителя."
            try:
                await self.registry.publish(job, state, note)
            except ProviderError:
                job.confirmed = False
            job.state = "failed" if state == "blocked" else state

    async def status(self, key):
        return self._job(key).describe()

    async def list(self):
        return [j.describe() for j in self.jobs.values()]

    async def stop(self, key):
        job = self._job(key)
        async with job.lock:
            if job.state != "running" or not job.task or job.task.done():
                raise Conflict("Агент уже завершил работу.")
            job.state = "stopping"
            job.task.cancel()
            await asyncio.shield(job.task)
            return job.describe()

    async def _continue(self, key, text=None):
        job = self._job(key)
        async with job.lock:
            self._check()
            if not job.resumable or not job.task or not job.task.done():
                raise Conflict("Нельзя начать новый ход агента.")
            return await self._start(job, text or job.pending or job.assignment.task)

    async def resume(self, key):
        return await self._continue(key)

    async def send(self, key, message):
        return await self._continue(key, message.message)

    async def close(self):
        self.closing = True
        await asyncio.gather(
            *(self.stop(j.key) for j in list(self.jobs.values()) if j.state == "running"),
            return_exceptions=True,
        )
        await asyncio.gather(
            *(j.task for j in self.jobs.values() if j.task and not j.task.done()), return_exceptions=True
        )


def build_workers(config):
    """Children have no delegation tool, board reader, Python tool or access to local controls."""
    if config.delegation is None or config.board is None:
        return None
    from functools import partial

    from src.harness.codex import CodexHarness
    from src.harness.hermes import HermesHarness

    factories = {}
    if codex := config.delegation.codex:
        factories["codex"] = partial(
            CodexHarness,
            model=codex.model,
            effort=codex.effort,
            web_search=codex.web_search,
            timeout=config.delegation.timeout,
        )
    if hermes := config.delegation.hermes:
        factories["hermes"] = partial(
            HermesHarness,
            base_url=hermes.base_url,
            model=hermes.model,
            stop_timeout=hermes.stop_timeout,
            api_key=hermes.api_key.get_secret_value() if hermes.api_key else None,
        )
    return HarnessRuntime(
        config.delegation, WorkspaceRegistry(config.board.port, socket=config.board.socket), factories
    )
