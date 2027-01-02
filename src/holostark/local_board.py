"""Project the latest local agent results onto the existing HoloStark screen."""

import asyncio
from pathlib import Path

from .agent import AgentState
from .board import DetailedFrame, Workspace
from .catalog import RecentRun
from .errors import ProviderError
from .agents import AgentSpec


def _card(spec: AgentSpec, events: list[dict]) -> dict:
    base = {
        "run": spec.run,
        "agent": spec.agent,
        "callsign": spec.agent,
        "title": spec.title,
        "role": "Python",
    }
    try:
        history, runs = spec.journal()
        if not history:
            timestamp = (spec.directory / "agent.json").stat().st_mtime_ns // 1_000_000
            result = {"state": "queued", "ts": timestamp, "note": "Ready for the first run"}
        else:
            result = history[0]
            if result["state"] == "working" and spec.status() not in (AgentState.RUNNING, AgentState.STOPPING):
                result.update(state="stopped", note="Run ended without a final report")
            events.extend(base | entry for entry in history)
            if runs:
                result = dict(result, sdk_execution=runs[0]["execution"])
    except (OSError, ValueError):
        result = {"state": "blocked", "ts": 0, "note": "Check the agent's local files"}
    return base | result


class LocalBoard:
    """The screen sees approved notes. The assistant gets the standard smaller projection."""

    def __init__(self, agents: dict[str, AgentSpec]):
        self.agents = agents

    @staticmethod
    def _read(specs: tuple[AgentSpec, ...]) -> dict:
        events = []
        cards = [_card(spec, events) for spec in specs]
        chats = [{"run": run, "title": run} for run in sorted({card["run"] for card in cards})]
        projects = [{"id": "local", "title": "Local agents", "chats": chats}] if chats else []
        events.sort(key=lambda event: event["ts"], reverse=True)
        return {"projects": projects, "cards": cards, "events": events, "tasks": []}

    async def screen(self) -> DetailedFrame:
        return DetailedFrame.model_validate(await asyncio.to_thread(self._read, tuple(self.agents.values())))

    async def recent(self, run: str, agent: str) -> list[RecentRun]:
        spec = self.agents.get(agent)
        if not spec or spec.run != run:
            return []

        def load():
            _, rows = spec.journal()
            state = spec.status()
            for index, row in enumerate(rows):
                if row["state"] == "working" and (index or state not in (AgentState.RUNNING, AgentState.STOPPING)):
                    row.update(state="stopped", note="Run ended without a final report")
            return [RecentRun(mode="sdk", **row) for row in rows]

        try:
            return await asyncio.to_thread(load)
        except (ValueError, OSError) as exc:
            raise ProviderError("Could not read agent history.") from exc

    async def snapshot(self) -> Workspace:
        return Workspace.model_validate(await asyncio.to_thread(self._read, tuple(self.agents.values())))


def serve(root: Path, port: int) -> None:
    import uvicorn

    from .app import create_app
    from .config import ConsoleConfig, LocalBoardSettings, MicrophoneSettings

    config = ConsoleConfig(
        board=LocalBoardSettings(type="local", agent_directory=str(root)),
        microphone=MicrophoneSettings(enabled=False),
    )
    app = create_app(native=False, port=port, start_on_display=True, console_config=config)
    print(f"Agent board · http://127.0.0.1:{port}/#board?tab=agents", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=port, proxy_headers=False, access_log=False)
