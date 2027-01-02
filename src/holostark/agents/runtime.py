"""Single-pass Python agents share the native lifecycle and one execution lock."""

from __future__ import annotations

import sys
import time
from abc import abstractmethod
from collections.abc import Callable
from importlib.util import module_from_spec, spec_from_file_location
from threading import RLock
from uuid import uuid4

from ..agent import AgentState, IAgent, RunResult
from .catalog import HISTORY_LIMIT, AgentSpec
from .files import write_json


class AgentError(Exception):
    """A fixed, public explanation safe for both the terminal and the board."""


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
        history, runs = self.spec.journal()
        now = time.time_ns() // 1_000_000
        if start:
            self._execution = uuid4().hex
            runs.insert(0, {"execution": self._execution, "started_ms": now, "updated_ms": now})
            event.update(start_hook="sdk", delivery_id=self._execution)
        else:
            if not runs or runs[0]["execution"] != self._execution or runs[0]["state"] != "working":
                raise ValueError("Worker no longer owns this execution")
            event["if_invocation"] = self._execution
        latest = {"note": note, "state": state, "ts": now}
        runs[0].update(state=state, note=note, updated_ms=max(now, runs[0]["updated_ms"]))
        write_json(
            self.directory / ".history.json",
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
        except (KeyboardInterrupt, SystemExit):
            self._report("stopped", "Check stopped")
            raise
        except AgentError as error:
            self._report("blocked", str(error).strip()[:500] or "Check failed.")
            return RunResult.FAILED
        except Exception as error:  # noqa: BLE001 - user code is an isolation boundary
            # Provider exceptions frequently contain URLs with credentials.
            self._report("blocked", f"Check failed ({type(error).__name__}). Inspect the agent locally.")
            return RunResult.FAILED
        self._report("done", note)
        return RunResult.OK


def load_agent(spec: AgentSpec, publish: Callable[[dict], None] | None = None) -> LocalAgent:
    """Load one explicit entry point as a package, allowing relative imports."""
    entry = spec.directory / "agent.py"
    if entry.is_symlink() or not entry.is_file():
        raise ValueError(f"Expected a regular {spec.agent}/agent.py")
    # Relative imports are cached by package name. Projects can reuse the same agent ID.
    name = "_holostark_agent_" + str(spec.directory.resolve()).encode().hex()
    source = spec_from_file_location(name, entry, submodule_search_locations=[str(spec.directory)])
    if source is None or source.loader is None:
        raise ValueError("Cannot load agent.py")
    try:
        module = module_from_spec(source)
        sys.modules[name] = module
        source.loader.exec_module(module)
        if not isinstance(module.Agent, type) or not issubclass(module.Agent, LocalAgent):
            raise TypeError
        return module.Agent(spec, publish)
    except Exception as error:  # noqa: BLE001 - exclude raw import errors and credentials
        raise ValueError(
            f"Check class Agent(LocalAgent) in {spec.agent}/agent.py ({type(error).__name__})"
        ) from None
