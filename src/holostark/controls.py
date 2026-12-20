"""Manual controls are configured on the server, never inferred from agent reports."""
import asyncio
from contextlib import suppress
import os
import signal
from typing import Literal, Protocol

from fastapi import FastAPI, HTTPException, Request
import httpx

from .config import AgentSettings, BoardSettings, ConsoleConfig, MonitorSettings, ProcessSettings, Settings
from .errors import ProviderError
from .workspace import Conflict


class Switch(Settings):
    action: Literal["start", "stop"]


class IAgentControl(Protocol):
    config: AgentSettings

    async def status(self) -> dict: ...
    async def apply(self, action: str) -> None: ...
    async def close(self) -> None: ...


class HoloStarMonitor:
    """Use the existing worker switch. Stopping can take until the current pass finishes."""

    def __init__(self, config: MonitorSettings, port: int, transport=None):
        self.config = config
        self.origin = f"http://127.0.0.1:{port}"
        self.transport = transport

    async def _request(self, action=None):
        cfg = self.config
        try:
            async with asyncio.timeout(4), httpx.AsyncClient(
                base_url=self.origin, trust_env=False, follow_redirects=False, transport=self.transport
            ) as client:
                if action:
                    response = await client.post("/api/" + cfg.endpoint, headers={"Origin": self.origin},
                                                 json={"run": cfg.run, "agent": cfg.agent, "action": action})
                else:
                    response = await client.get("/api/board", params={"run": cfg.run})
                response.raise_for_status()
                data = response.json()
                if not isinstance(data, dict):
                    raise ValueError
                return data
        except (httpx.HTTPError, TimeoutError, ValueError) as exc:
            raise ProviderError("Нет подтверждения от сервиса агента. Проверьте статус.") from exc

    async def status(self):
        data = await self._request()
        cfg = self.config
        state = data.get(cfg.state_field)
        cards = data.get("cards")
        if (data.get("run") != cfg.run or state not in ("enabled", "running", "paused", "stopping")
                or not isinstance(cards, list)
                or not any(isinstance(c, dict) and c.get("agent") == cfg.agent for c in cards)):
            raise ProviderError("Мониторинг недоступен.")
        details = []
        options = data.get(cfg.options_field)
        if cfg.labels:
            if not isinstance(options, dict) or not all(type(options.get(k)) is bool for k in cfg.labels):
                if state == "paused":
                    raise ProviderError("Настройки не подтверждены.")
            else:
                details = [label for k, label in cfg.labels.items() if options[k]]
        return {"state": state, "enabled": details}

    async def apply(self, action: str):
        state = (await self.status())["state"]
        if not ((action == "start" and state == "paused") or
                (action == "stop" and state in ("running", "enabled"))):
            raise Conflict("Состояние изменилось. Проверьте мониторинг.")
        result = await self._request(action)
        allowed = ("enabled", "running") if action == "start" else ("paused", "stopping")
        if result.get("state") not in allowed:
            raise ProviderError("Смена режима не подтверждена.")

    async def close(self):
        # The scheduler belongs to the external service.
        pass


class ProcessControl:
    """Own one foreground command, with no browser-supplied arguments or shell."""

    def __init__(self, config: ProcessSettings):
        self.config = config
        self.child = None

    async def status(self):
        if self.child is None:
            return {"state": "stopped"}
        code = self.child.returncode
        return {"state": "running" if code is None else "failed" if code else "done"}

    async def apply(self, action: str):
        active = self.child is not None and self.child.returncode is None
        if active != (action == "stop"):
            raise Conflict("Состояние агента изменилось.")
        if active:
            await self.close()
            return
        env = {key: os.environ[key] for key in ("HOME", "PATH", "LANG", "TMPDIR", "SystemRoot") if key in os.environ}
        env.update(RUN=self.config.run, AGENT_ID=self.config.agent)
        try:
            self.child = await asyncio.create_subprocess_exec(
                *self.config.command, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                env=env, start_new_session=os.name == "posix")
        except (OSError, ValueError) as exc:
            raise ProviderError("Не удалось запустить команду агента. Проверьте конфигурацию.") from exc

    async def close(self):
        child = self.child
        if child is None or child.returncode is not None:
            return
        with suppress(ProcessLookupError):
            if os.name == "posix":
                os.killpg(child.pid, signal.SIGTERM)
            else:
                child.terminate()
        try:
            async with asyncio.timeout(3):
                await child.wait()
                # A foreground worker can exit before its children finish stopping.
                if os.name == "posix":
                    with suppress(ProcessLookupError):
                        while True:
                            os.killpg(child.pid, 0)
                            await asyncio.sleep(.05)
        except TimeoutError:
            with suppress(ProcessLookupError):
                if os.name == "posix":
                    os.killpg(child.pid, signal.SIGKILL)
                else:
                    child.kill()
            await child.wait()
        self.child = None


class AgentControls:
    def __init__(self, config: ConsoleConfig):
        self.targets: dict[str, IAgentControl] = {}
        self.locks = {}
        if config.board:
            for key, item in config.agent_controls.items():
                if isinstance(item, ProcessSettings):
                    self.targets[key] = ProcessControl(item)
                elif isinstance(config.board, BoardSettings):
                    self.targets[key] = HoloStarMonitor(item, config.board.port)
                self.locks[key] = asyncio.Lock()

    async def describe(self, key):
        target = self.targets[key]
        config = target.config
        try:
            status = await target.status()
        except ProviderError:
            status = {"state": "unavailable"}
        return {"id": key, "name": config.name, "type": config.type,
                "run": config.run, "agent": config.agent, **status}

    async def close(self):
        await asyncio.gather(*(target.close() for target in self.targets.values()))


def install_controls(app: FastAPI, token: str):
    def require_console(request):
        # Also checked by the common Host/Origin middleware. No voice tool exposes this API.
        if request.headers.get("x-voice-token") != token or (
                request.method == "POST" and not request.headers.get("origin")):
            raise HTTPException(403)
        controls = app.state.controls
        if not controls.targets:
            raise HTTPException(404)
        return controls

    @app.get("/api/workspace/controls")
    async def list_controls(request: Request):
        controls = require_console(request)
        return await asyncio.gather(*(controls.describe(key) for key in controls.targets))

    @app.post("/api/workspace/controls/{key}")
    async def switch(key: str, body: Switch, request: Request):
        controls = require_console(request)
        if key not in controls.targets:
            raise HTTPException(404)
        if controls.locks[key].locked():
            raise Conflict("Подождите подтверждения.")
        async with controls.locks[key]:
            await controls.targets[key].apply(body.action)
            return await controls.describe(key)
