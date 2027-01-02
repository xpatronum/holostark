"""Single-pass agents share the native lifecycle and one execution lock."""

from __future__ import annotations

import asyncio
import sys
import time
from abc import abstractmethod
from collections.abc import Callable, Coroutine
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from inspect import iscoroutine
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING
from uuid import uuid4

from ..agent import AgentState, IAgent, RunResult
from ..errors import AgentError
from .catalog import HISTORY_LIMIT, AgentSpec
from .context import AgentContext
from .files import write_json
from .workspace import AgentChannel, IAgentWorkspace

if TYPE_CHECKING:
    from .manifest import PythonManifest


def _summary(note: str) -> str:
    if not isinstance(note, str) or not 1 <= len(note.strip()) <= 500:
        raise AgentError("Return a summary of 1–500 characters.")
    return note.strip()


class LocalAgent(IAgent):
    """Implement check() only. The runtime owns pause, exclusivity and reporting."""

    def __init__(self, spec: AgentSpec, publish: Callable[[dict], None] | None = None):
        self.spec = spec
        self.directory = spec.directory
        self._publish = publish
        self._execution: str | None = None
        self._report_lock = RLock()

    @abstractmethod
    def check(self) -> str:
        """Do one bounded pass and return a public, human-readable summary."""

    def status(self) -> AgentState:
        return self.spec.status()

    def pause(self) -> AgentState:
        return self.spec.pause()

    def resume(self) -> AgentState:
        return self.spec.resume()

    def progress(self, note: str) -> None:
        self._report("working", _summary(note))

    def _report(self, state: str, note: str, *, start: bool = False) -> None:
        # The file lock excludes other passes. Callbacks within this pass can
        # still race the final result, so serialize the journal and its delivery.
        with self._report_lock:
            event = self._record(state, note, start=start)
            if state != "working":
                self._execution = None
            if self._publish:
                self._publish(event)

    def _record(self, state: str, note: str, *, start: bool) -> dict:
        event = {
            "run": self.spec.run,
            "agent": self.spec.agent,
            "title": self.spec.title,
            "state": state,
            "note": note,
        }
        now = time.time_ns() // 1_000_000
        if start:
            history, runs = self.spec.journal()
            self._execution = uuid4().hex
            runs.insert(0, {"execution": self._execution, "started_ms": now, "updated_ms": now})
            event.update(start_hook="sdk", delivery_id=self._execution)
        else:
            history, runs = self.spec.running_journal(self._execution)
            event["if_invocation"] = self._execution
        latest = {"note": note, "state": state, "ts": now}
        runs[0].update(state=state, note=note, updated_ms=max(now, runs[0]["updated_ms"]))
        write_json(
            self.spec.state_file("history.json"),
            {
                "agent": self.spec.agent,
                "run": self.spec.run,
                "events": [latest, *history[: HISTORY_LIMIT - 1]],
                "runs": runs[:HISTORY_LIMIT],
            },
        )
        return event

    def run(self) -> RunResult:
        with self.spec.claim() as acquired:
            if not acquired:
                return RunResult.BUSY
            try:
                return self._run_pass()
            finally:
                with self._report_lock:
                    self._execution = None

    def _run_pass(self) -> RunResult:
        self._report("working", "Check started", start=True)
        try:
            note = _summary(self.check())
        except KeyboardInterrupt:
            self._report("stopped", "Check stopped")
            raise
        except (asyncio.CancelledError, SystemExit):
            self._report("stopped", "Check stopped")
            return RunResult.FAILED
        except AgentError as error:
            self._report("blocked", str(error).strip()[:500] or "Check failed.")
            return RunResult.FAILED
        except Exception as error:  # noqa: BLE001 - user code is an isolation boundary
            # Provider exceptions frequently contain URLs with credentials.
            self._report(
                "blocked",
                f"Check failed ({type(error).__name__}). Inspect the agent locally.",
            )
            return RunResult.FAILED
        self._report("done", note)
        return RunResult.OK


def _module(entry: Path, manifest: Path):
    """Keep relative imports private to a binding, even when two agents share code."""
    if entry.is_symlink() or not entry.is_file():
        raise ValueError("Expected a regular Python file")
    binding = f"{manifest.resolve()}\0{entry.resolve()}"
    name = "_holostark_agent_" + sha256(binding.encode()).hexdigest()
    source = spec_from_file_location(name, entry, submodule_search_locations=[str(entry.parent)])
    if source is None or source.loader is None:
        raise ValueError("Cannot load the agent module")
    module = module_from_spec(source)
    sys.modules[name] = module
    try:
        source.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


class _YamlAgent(LocalAgent):
    """Bind the selected handler only after the lock and pause checks."""

    def __init__(self, spec: AgentSpec, publish: Callable[[dict], None] | None, workspace: IAgentWorkspace | None):
        super().__init__(spec, publish)
        self._workspace = workspace

    def check(self) -> str:
        from .manifest import AgentManifest, AssistantManifest

        config, revision = AgentManifest.read(self.spec.manifest)
        if revision != self.spec.revision:
            raise AgentError("Reload the agent after changing its manifest.")
        instructions = config.read_instructions(self.directory)
        if isinstance(config, AssistantManifest):
            from .assistant import run_assistant

            result = run_assistant(config, instructions, self.spec.state_file("result.txt"))
        else:
            result = self._invoke(config, instructions)
        if not iscoroutine(result):
            return result
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(result)
        result.close()
        raise AgentError("In an async application use await asyncio.to_thread(agent.run).")

    def _invoke(self, config: PythonManifest, instructions: str) -> str | Coroutine:
        entry, function = config.target(self.directory)
        execution = self._execution

        def require_active() -> None:
            if execution is None or self._execution != execution:
                raise ValueError("Worker no longer owns this execution")

        def progress(note: str) -> None:
            with self._report_lock:
                require_active()
                self.progress(note)

        channel = None
        if self._workspace is not None:
            channel = AgentChannel(self.spec.run, self.spec.agent, self._workspace, require_active)

        context = AgentContext(
            agent=self.spec.agent,
            run=self.spec.run,
            directory=self.directory,
            paths=config.resolve_paths(self.directory),
            settings=config.settings,
            progress=progress,
            instructions=instructions,
            _channel=channel,
        )
        try:
            check = getattr(_module(entry, self.spec.manifest), function)
            if not callable(check) or isinstance(check, type):
                raise TypeError
        except Exception as error:  # noqa: BLE001 - module imports may raise private provider errors
            raise AgentError(f"Check the Python entrypoint ({type(error).__name__}).") from None
        return check(context)


def load_agent(
    spec: AgentSpec | str | Path,
    publish: Callable[[dict], None] | None = None,
    *,
    workspace: IAgentWorkspace | None = None,
) -> LocalAgent:
    """Bind a worker. Status callbacks and Python handler workspace access are independent."""
    if not isinstance(spec, AgentSpec):
        spec = AgentSpec.from_file(spec)
    if spec.yaml_path:
        return _YamlAgent(spec, publish, workspace)
    try:
        module = _module(spec.directory / "agent.py", spec.manifest)
        if not isinstance(module.Agent, type) or not issubclass(module.Agent, LocalAgent):
            raise TypeError
        return module.Agent(spec, publish)
    except (Exception, SystemExit, asyncio.CancelledError) as error:  # noqa: BLE001 - user code
        raise ValueError(
            f"Check class Agent(LocalAgent) in {spec.agent}/agent.py ({type(error).__name__})"
        ) from None
