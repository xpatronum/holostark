"""Project the latest local agent results onto the existing HoloStark screen."""

import asyncio
from pathlib import Path

from .agent import AgentState
from .board import DetailedFrame, Workspace
from .sdk import AgentSpec


def _card(spec: AgentSpec, events: list[dict]) -> dict:
    base = {
        "run": spec.run,
        "agent": spec.agent,
        "callsign": spec.agent,
        "title": spec.title,
        "role": "Python",
    }
    try:
        state = spec.status()
        history = spec.history()
        if not history:
            timestamp = (spec.directory / "agent.json").stat().st_mtime_ns // 1_000_000
            result = {"state": "queued", "ts": timestamp, "note": "Готов к первому запуску"}
        else:
            result = history[0]
            if result["state"] == "working" and state not in (AgentState.RUNNING, AgentState.STOPPING):
                result.update(state="stopped", note="Проход завершился без итогового отчёта")
            events.extend(base | entry for entry in history)
    except (OSError, ValueError):
        result = {"state": "blocked", "ts": 0, "note": "Проверьте локальные файлы агента"}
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
        projects = [{"id": "local", "title": "Локальные агенты", "chats": chats}] if chats else []
        events.sort(key=lambda event: event["ts"], reverse=True)
        return {"projects": projects, "cards": cards, "events": events, "tasks": []}

    async def screen(self) -> DetailedFrame:
        return DetailedFrame.model_validate(await asyncio.to_thread(self._read, tuple(self.agents.values())))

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
