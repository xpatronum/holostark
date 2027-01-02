"""Manual controls are configured on the server, never inferred from agent reports."""
import asyncio
import os
import signal
import sys
from contextlib import suppress
from pathlib import Path
from typing import Literal, Protocol

from fastapi import FastAPI, HTTPException, Request
from pydantic import Field

from .jobs import Assignment, Followup, IAgentRuntime, build_workers
from .board import HoloStarClient
from .config import (
    AgentSettings,
    BoardSettings,
    ConsoleConfig,
    ControlId,
    LocalBoardSettings,
    MonitorSettings,
    ProcessSettings,
    Settings,
)
from .errors import Conflict, ProviderError
from .inbox import Question, Reply
from .agents.catalog import MAX_AGENTS, AgentSpec, discover
from .agents.scaffold import create
from .workspace import Key


class Switch(Settings):
    action: Literal["start", "stop", "pause", "resume"]


class IAgentControl(Protocol):
    config: AgentSettings
    stop_action: str
    resume_action: str

    def actions(self, state: str) -> list[str]: ...
    async def status(self) -> dict: ...
    async def apply(self, action: str) -> None: ...
    async def close(self) -> None: ...


class Option(Settings):
    key: ControlId
    enabled: bool


class HoloStarMonitor(HoloStarClient):
    """Monitor commands and private replies are opt-in, bound to one configured target."""

    stop_action, resume_action = "pause", "resume"

    def __init__(self, config: MonitorSettings, port: int, transport=None, *, socket=None):
        super().__init__(port, socket=socket, transport=transport)
        self.config = config

    async def _request(self, endpoint, payload=None, *, inbox=False):
        headers = {"Origin": self.origin}
        if inbox:
            headers["X-HoloStar-Inbox"] = "1"
        params = {"run": self.config.run} if endpoint == "board" else None
        return await self.request_json(endpoint, payload, params=params, headers=headers,
                                       expected=list if inbox and payload is None else dict,
                                       accepted=inbox and payload is not None)

    async def status(self):
        data = await self._request("board")
        cfg = self.config
        state = data.get(cfg.state_field)
        cards = data.get("cards")
        if (data.get("run") != cfg.run or state not in ("enabled", "running", "paused", "stopping")
                or not isinstance(cards, list)
                or not any(isinstance(c, dict) and c.get("agent") == cfg.agent for c in cards)):
            raise ProviderError("Мониторинг недоступен.")
        result = {"state": state, "enabled": []}
        options = data.get(cfg.options_field)
        if cfg.labels:
            if not isinstance(options, dict) or not all(type(options.get(k)) is bool for k in cfg.labels):
                if state == "paused" or cfg.settings_endpoint:
                    raise ProviderError("Настройки не подтверждены.")
            else:
                result["enabled"] = [label for k, label in cfg.labels.items() if options[k]]
                if cfg.settings_endpoint:
                    result["options"] = [{"key": k, "label": label, "enabled": options[k]}
                                         for k, label in cfg.labels.items()]
        if cfg.inbox:
            result["inbox"] = True
        return result

    def actions(self, state):
        if state in ("enabled", "running"):
            return ["pause"]
        return ["resume"] if state == "paused" else []

    async def apply(self, action: str):
        # Older consoles and the scheduler use start/stop for the same switches.
        action = {"stop": "pause", "start": "resume"}.get(action, action)
        state = (await self.status())["state"]
        if action not in self.actions(state):
            raise Conflict("Состояние изменилось. Проверьте мониторинг.")
        cfg = self.config
        action = "start" if action == "resume" else "stop"
        result = await self._request(cfg.endpoint, {"run": cfg.run, "agent": cfg.agent, "action": action})
        allowed = ("enabled", "running") if action == "start" else ("paused", "stopping")
        if result.get("state") not in allowed:
            raise ProviderError("Смена режима не подтверждена.")

    async def configure(self, option: Option):
        cfg = self.config
        if not cfg.settings_endpoint or option.key not in cfg.labels:
            raise HTTPException(404)
        await self.status()
        result = await self._request(cfg.settings_endpoint, {
            "run": cfg.run, "agent": cfg.agent, **option.model_dump()
        })
        if result.get(option.key) is not option.enabled:
            raise ProviderError("Изменение настройки не подтверждено.")

    async def questions(self):
        cfg = self.config.inbox
        if not cfg:
            raise HTTPException(404)
        rows = await self._request(cfg.endpoint, inbox=True)
        try:
            items = [Question.from_row(row, cfg) for row in rows]
            if len({item.id for item in items}) != len(items):
                raise ValueError
            return items
        except (TypeError, ValueError) as exc:
            raise ProviderError("Проверьте формат очереди ответов.") from exc

    async def enqueue(self, reply: Reply):
        cfg = self.config.inbox
        if not cfg:
            raise HTTPException(404)
        if (await self.status())["state"] not in ("enabled", "running"):
            raise Conflict("Возобновите мониторинг перед отправкой.")
        if not any(q.id == reply.id and q.status == "open" and q.question for q in await self.questions()):
            raise Conflict("Вопрос изменился или ответ уже принят.")
        # The worker owns atomic deduplication and must recheck the conversation before delivery.
        result = await self._request(cfg.endpoint, reply.model_dump(), inbox=True)
        if result.get("status") != "queued":
            raise ProviderError("Постановка ответа в очередь не подтверждена.")

    async def close(self):
        # The scheduler belongs to the external service.
        pass


class ProcessControl:
    """Own one foreground command, with no browser-supplied arguments or shell."""

    stop_action, resume_action = "stop", "start"

    def __init__(self, config: ProcessSettings, *, socket: str | None = None):
        self.config = config
        self.socket = socket
        self.child = None

    async def status(self):
        if self.child is None:
            return {"state": "stopped"}
        code = self.child.returncode
        return {"state": "running" if code is None else "failed" if code else "done"}

    def actions(self, state):
        if state == "running":
            return ["stop"]
        return ["start"] if state in ("stopped", "failed", "done") else []

    async def apply(self, action: str):
        active = self.child is not None and self.child.returncode is None
        if action not in ("start", "stop") or active != (action == "stop"):
            raise Conflict("Состояние агента изменилось.")
        if active:
            await self.close()
            return
        env = {key: os.environ[key] for key in ("HOME", "PATH", "LANG", "TMPDIR", "SystemRoot") if key in os.environ}
        env.update(RUN=self.config.run, AGENT_ID=self.config.agent)
        if self.socket:
            env["HOLOSTARK_SOCKET"] = self.socket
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


class LocalSettings(AgentSettings):
    type: Literal["local"] = "local"


class NewLocalAgent(Settings):
    name: ControlId
    run: ControlId
    title: str = Field(max_length=80)
    template: Literal["basic", "telegram"]


class LocalControl:
    """A trusted manifest contributes one fixed command and a persistent pause switch."""

    stop_action, resume_action = "pause", "resume"

    def __init__(self, spec: AgentSpec, socket: str | None):
        self.spec = spec
        self.config = LocalSettings(run=spec.run, agent=spec.agent, name=spec.title)
        self.can_start = bool(socket) or not spec.needs_workspace
        operation = "serve" if spec.event_driven else "run"
        command = [sys.executable, "-I", "-B", "-m", "holostark.agents", operation,
                   spec.agent, "--directory", str(spec.root), "--expect-revision", spec.revision]
        if socket:
            command.append("--publish")
        self.process = ProcessControl(ProcessSettings(
            type="process", run=spec.run, agent=spec.agent, name=spec.title, command=command
        ), socket=socket)

    async def status(self):
        try:
            state = (await asyncio.to_thread(self.spec.status)).value
        except OSError as exc:
            raise ProviderError("Could not read the agent status.") from exc
        process = (await self.process.status())["state"]
        if process == "running" and state == "enabled":
            state = "starting"
        elif state == "enabled" and not self.can_start:
            state = "unavailable"
        status = {"state": state, "failed": process == "failed"}
        if self.spec.event_driven:
            status.update(event_driven=True, requires_socket=not self.can_start)
        return status

    def actions(self, state):
        if state == "enabled":
            return ["start", "pause"]
        if state in ("running", "starting", "listening"):
            return ["pause"]
        if state == "paused":
            child = self.process.child
            if self.spec.event_driven and child is not None and child.returncode is None:
                return ["resume", "stop"]
            return ["resume"]
        return []

    async def apply(self, action):
        state = (await self.status())["state"]
        if action not in self.actions(state):
            raise Conflict("The local agent's status changed. Refresh and try again.")
        try:
            if action == "start":
                await self.process.apply("start")
            elif action == "stop":
                await self.process.apply("stop")
                self.process.child = None
            elif action == "pause":
                await asyncio.to_thread(self.spec.pause)
            else:
                await asyncio.to_thread(self.spec.resume)
        except (OSError, ValueError) as exc:
            raise ProviderError("Could not change the agent status.") from exc

    async def close(self):
        await self.process.close()


class AgentControls(IAgentRuntime):
    def __init__(self, config: ConsoleConfig):
        self.workers = build_workers(config)
        self.targets: dict[str, IAgentControl] = {}
        self.local_agents: dict[str, AgentSpec] = {}
        self.create_lock = asyncio.Lock()
        self.directory = Path(config.board.agent_directory) if isinstance(config.board, LocalBoardSettings) else None
        self.locks = {}
        if config.board:
            for key, item in config.agent_controls.items():
                if isinstance(item, ProcessSettings):
                    self.targets[key] = ProcessControl(item)
                elif isinstance(config.board, BoardSettings):
                    self.targets[key] = HoloStarMonitor(item, config.board.port, socket=config.board.socket)
                self.locks[key] = asyncio.Lock()
        board = config.board
        if board and board.agent_directory:
            catalog = discover(Path(board.agent_directory))
            if len(self.targets) + len(catalog) > MAX_AGENTS:
                raise ValueError(f"Configure at most {MAX_AGENTS} agent controls")
            for spec in catalog.values():
                if self._duplicate(spec):
                    raise ValueError("Duplicate local agent control")
                self._attach(spec, board.socket if isinstance(board, BoardSettings) else None)

    def _attach(self, spec: AgentSpec, socket: str | None = None):
        self.targets[spec.agent] = LocalControl(spec, socket)
        self.locks[spec.agent] = asyncio.Lock()
        self.local_agents[spec.agent] = spec

    def _duplicate(self, spec: AgentSpec) -> bool:
        return spec.agent in self.targets or any(
            item.run == spec.run and (item.agent == spec.agent or item.name == spec.title)
            for item in (target.config for target in self.targets.values())
        )

    async def create_local(self, body: NewLocalAgent):
        if self.directory is None:
            raise HTTPException(404)

        async with self.create_lock:
            if len(self.targets) >= MAX_AGENTS:
                raise Conflict(f"This board supports up to {MAX_AGENTS} agents.")
            try:
                spec = AgentSpec(self.directory / body.name, body.run, body.title)
                if self._duplicate(spec):
                    raise Conflict("This agent ID or display name is already in use. Choose another.")
                await asyncio.to_thread(create, self.directory, body.name, body.run, body.title, body.template)
            except (OSError, ValueError) as exc:
                raise Conflict(
                    "Check the agent folder name and permissions. Existing files are unchanged."
                ) from exc
            self._attach(spec)
            return await self.describe(body.name)

    async def _discover_new(self):
        # A local dashboard can stay open while a developer runs "new" in another
        # terminal. Do not change any existing binding or shared workspace grants.
        if self.directory is None or len(self.targets) >= MAX_AGENTS:
            return
        async with self.create_lock:
            try:
                catalog = await asyncio.to_thread(discover, self.directory, exclude=frozenset(self.local_agents))
            except (OSError, ValueError):
                # An incomplete edit must not disable controls for the other agents.
                return
            for spec in catalog.values():
                if len(self.targets) < MAX_AGENTS and not self._duplicate(spec):
                    self._attach(spec)

    def monitor(self, key: str) -> HoloStarMonitor:
        target = self.targets.get(key)
        if not isinstance(target, HoloStarMonitor):
            raise HTTPException(404)
        return target

    def lock(self, key: str):
        if key not in self.targets:
            raise HTTPException(404)
        if self.locks[key].locked():
            raise Conflict("Подождите подтверждения.")
        return self.locks[key]

    async def describe(self, key):
        target = self.targets[key]
        config = target.config
        try:
            status = await target.status()
        except ProviderError:
            status = {"state": "unavailable"}
        return {"id": key, "name": config.name, "type": config.type,
                "run": config.run, "agent": config.agent, "actions": target.actions(status["state"]), **status}

    async def list(self):
        await self._discover_new()
        rows = await asyncio.gather(*(self.describe(key) for key in self.targets))
        if self.workers:
            rows.extend(await self.workers.list())
        return rows

    def _delegate(self, key=None):
        if not self.workers or (key is not None and key not in self.workers.jobs):
            raise HTTPException(404)
        return self.workers

    async def status(self, key):
        if key in self.targets:
            return await self.describe(key)
        return await self._delegate(key).status(key)

    async def spawn(self, assignment):
        return await self._delegate().spawn(assignment)

    async def send(self, key, message):
        return await self._delegate(key).send(key, message)

    async def switch(self, key: str, action: str):
        if key not in self.targets:
            if action not in ("start", "stop"):
                raise HTTPException(404)
            runtime = self._delegate(key)
            return await (runtime.stop(key) if action == "stop" else runtime.resume(key))
        async with self.lock(key):
            await self.targets[key].apply(action)
            return await self.describe(key)

    async def stop(self, key):
        target = self.targets.get(key)
        return await self.switch(key, target.stop_action if target else "stop")

    async def resume(self, key):
        target = self.targets.get(key)
        return await self.switch(key, target.resume_action if target else "start")

    async def close(self):
        if self.workers:
            await self.workers.close()
        await asyncio.gather(*(target.close() for target in self.targets.values()))


def install_controls(app: FastAPI, token: str):
    def require_console(request):
        # Also checked by the common Host/Origin middleware. No voice tool exposes this API.
        if request.headers.get("x-voice-token") != token or (
                request.method == "POST" and not request.headers.get("origin")):
            raise HTTPException(403)
        controls = app.state.controls
        if not controls.targets and not controls.workers and controls.directory is None:
            raise HTTPException(404)
        return controls

    def require_catalog(request):
        if app.state.board is None:
            raise HTTPException(404)
        if request.headers.get("x-voice-token") != token:
            raise HTTPException(403)
        return app.state.catalog

    @app.get("/api/workspace/catalog")
    async def catalog(request: Request, run: Key | None = None):
        return await require_catalog(request).list(run)

    @app.get("/api/workspace/catalog/history")
    async def history(request: Request, run: Key, agent: Key):
        return await require_catalog(request).history(run, agent)

    @app.get("/api/workspace/controls")
    async def list_controls(request: Request):
        require_console(request)
        return await app.state.catalog.controls()

    @app.post("/api/workspace/local-agents", status_code=201)
    async def create_local(body: NewLocalAgent, request: Request):
        return await require_console(request).create_local(body)

    @app.get("/api/workspace/controls/{key}")
    async def control_status(key: str, request: Request):
        return await require_console(request).status(key)

    @app.get("/api/workspace/delegations")
    async def delegation_settings(request: Request):
        runtime = require_console(request).workers
        if not runtime:
            return {"providers":[]}
        return {"providers":list(runtime.factories),"run":runtime.policy.run,"limit":runtime.policy.limit}

    @app.post("/api/workspace/delegations",status_code=201)
    async def spawn(body: Assignment, request: Request):
        return await require_console(request).spawn(body)

    @app.post("/api/workspace/controls/{key}/message")
    async def message(key: str, body: Followup, request: Request):
        return await require_console(request).send(key,body)

    @app.post("/api/workspace/controls/{key}")
    async def switch(key: str, body: Switch, request: Request):
        controls = require_console(request)
        return await controls.switch(key, body.action)

    @app.post("/api/workspace/controls/{key}/settings")
    async def change_option(key: str, body: Option, request: Request):
        controls = require_console(request)
        async with controls.lock(key):
            await controls.monitor(key).configure(body)
            return await controls.describe(key)

    @app.get("/api/workspace/controls/{key}/inbox")
    async def inbox(key: str, request: Request):
        return await require_console(request).monitor(key).questions()

    @app.post("/api/workspace/controls/{key}/inbox", status_code=202)
    async def reply(key: str, body: Reply, request: Request):
        controls = require_console(request)
        async with controls.lock(key):
            await controls.monitor(key).enqueue(body)
            return {"status": "queued"}
