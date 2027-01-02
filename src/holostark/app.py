"""Loopback agent console with optional voice input and speech output."""

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import aclosing, asynccontextmanager, nullcontext, suppress
from functools import partial
import logging
import os
from pathlib import Path
import secrets
from threading import Event
import time

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse, RedirectResponse, Response

from holostark.stt import ISpeakerProfile, speaker_profile
from holostark.tts import ISpeechProvider
from src.asr.capture import endpoints, packets, profile_packets, windows_command
from src.holostark import features
from src.holostark.commands import PHRASES
from src.holostark.errors import Conflict, ProviderError
from src.holostark.analytics import BoardAnalytics
from src.holostark.catalog import AgentCatalog
from src.holostark.controls import AgentControls, install_controls
from src.holostark.local_board import LocalBoard
from src.holostark.collaboration import HoloStarCollaboration, SocketJournal
from src.holostark.board import HoloStarBacklog, HoloStarReader, IBacklog, TaskDraft
from src.holostark.display import BacklogScreen, HoloStar, WorkspaceScreen
from src.holostark.events import VoiceEvents
from src.holostark.config import Codex, ConsoleConfig, LocalBoardSettings, RethinkSettings, SpeechSettings, load_config
from src.holostark.live_status import LiveStatus
from src.holostark.workspace import ActivityHistory, WorkspaceBacklog, WorkspaceReader, install_workspace
from src.holostark.registry import build_registry
from src.holostark.launcher.platform import PROJECT, ROOT
from src.holostark.mask import IDisplay, IEventSink, IRegistry
from src.holostark.transport import install_dialogue, open_listener

UI = PROJECT / "src/asr/live_ui"
CONSOLE = PROJECT / "src/holostark/ui"
BOARD_ASSETS = {
    "live-status.js", "live-model.js", "live-cards.js", "live-bots.js", "live-status.css",
    "workspace.js", "holostar.js", "holostar.css", "board-view.js", "board-tasks.js",
    "activity.js", "activity.css", "executions.js", "orbit.js", "controls.js", "inbox.js",
    "trace.js", "trace-log.js", "trace-timeline.js", "trace-data.js", "trace.css",
    "archive.js", "analytics.js", "monitors.js", "catalog.js", "catalog.css",
}
OUTPUT = ROOT / "outputs/live_voice"
LIMITS = {"enroll": 25, "listen": 120, "noise": 20}
log = logging.getLogger("uvicorn.error")


def _listener(*args, **kwargs):
    """Load signal processing on the microphone worker only."""
    from src.asr.live_signal import Listener

    return Listener(*args, **kwargs)


def _configure_microphone(state, config: ConsoleConfig, path: Path | None, factory) -> None:
    """Enable input only when the requested chain can be used without skipping any gate."""
    voice = config.voice
    wake_id = voice.wakeword if isinstance(voice.wakeword, str) else "http" if voice.wakeword else None
    state.activation = "wake" if wake_id else "name" if voice.wake_name else "manual"
    state.follow_up_seconds = voice.follow_up_seconds if state.activation != "manual" else 0
    state.wake_name = voice.wake_name
    state.minimum_db = config.microphone.minimum_db
    state.wake_factory = None
    state.profile = None
    state.microphone = False
    providers = state.providers
    catalog = providers.describe()
    if not config.microphone.active or not catalog.get("asr"):
        return
    if features.missing("mic"):
        log.warning("Microphone disabled. Install holostark[stt] to use voice input.")
        return
    if wake_id:
        if wake_id not in catalog.get("wake", {}):
            log.warning("Microphone disabled. The selected wake detector is unavailable.")
            return
        state.wake_factory = partial(providers.create, "wake", wake_id)
    if factory is not None or voice.speaker:
        target = path or OUTPUT / "profile.json"
        try:
            if factory is not None:
                profile = factory(target)
            else:
                encoder = providers.create("speaker", voice.speaker)
                profile = speaker_profile(target, encoder=encoder, policy=voice)
            profile.status()
            state.profile = profile
        except Exception as exc:
            log.warning("Microphone disabled. Speaker profile unavailable (%s).", type(exc).__name__)
            return
    state.microphone = True


async def _prepare_cues(registry: IRegistry, settings: SpeechSettings) -> None:
    # Allow an opted-in plugin to prepare only fixed cues.
    wake = (settings.wake_reply, settings.repeat_wake_reply) if settings.model_cues else ()
    fixed = (*wake, settings.web_reply, settings.board_reply, settings.waiting_reply)
    if settings.cue_provider.mode != "same_turn":
        fixed = wake
    phrases = tuple(dict.fromkeys(p for p in fixed if p))
    if not phrases:
        return
    try:
        async with asyncio.timeout(90):
            key = await asyncio.to_thread(registry.default_speech)
            if key == "off":
                return
            provider = registry.create("speech", key)
            if isinstance(provider, ISpeechProvider):
                await provider.prepare(phrases)
    except Exception as exc:
        log.warning("Could not preload voice cues (%s)", type(exc).__name__)


def create_app(profile_path=None, port=8097, native=True, providers: IRegistry | None = None,
               events: Callable[[], IEventSink] = VoiceEvents,
               profile_factory: Callable[[Path], ISpeakerProfile] | None = None,
               display_factory: type[IDisplay] | None = HoloStar,
               start_on_display: bool = False, console_config: ConsoleConfig | None = None):
    token = secrets.token_urlsafe(32)
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    busy = asyncio.Lock()
    warming = asyncio.Lock()

    @asynccontextmanager
    async def lifespan(app):
        config = console_config or load_config()
        if console_config is None and (directory := os.getenv("HOLOSTARK_CONSOLE_AGENTS")):
            config = config.with_agents(Path(directory))
        if display_factory is None:
            config = config.model_copy(update={"board": None})
            if isinstance(config.harness, Codex):
                config.harness = config.harness.model_copy(update={"python": None})
        app.state.plotly = bool(config.board or (isinstance(config.harness, Codex) and config.harness.python))
        store = None
        app.state.journal = None
        app.state.live_status = None
        app.state.collaboration = None
        board = backlog = None
        app.state.controls = AgentControls(config)
        if isinstance(config.board, LocalBoardSettings):
            board = LocalBoard(app.state.controls.local_agents)
        elif isinstance(config.board, RethinkSettings):
            from src.holostark.rethink import RethinkWorkspace

            store = RethinkWorkspace(config.board)
            app.state.live_status = LiveStatus(config.board.live_projects, sources=config.board.live_sources)
            app.state.journal = store
            board = WorkspaceReader(store)
            if config.board.backlog:
                backlog = WorkspaceBacklog(store)
        elif config.board:
            activity = config.board.type == "workspace" and config.board.interactive
            board = HoloStarReader(config.board.port, socket=config.board.socket,
                                   interactive=config.board.interactive, activity=activity)
            if activity:
                app.state.journal = SocketJournal(board)
            if config.board.interactive:
                app.state.collaboration = HoloStarCollaboration(board)
            if config.board.backlog:
                backlog = HoloStarBacklog(config.board.port, board, socket=config.board.socket)
        app.state.workspace = store
        app.state.board = board
        sources, histories = {}, {}
        if board:
            if app.state.controls.local_agents and not isinstance(config.board, LocalBoardSettings):
                sources["local"] = histories["local"] = LocalBoard(app.state.controls.local_agents)
            sources[config.board.type] = board
            if isinstance(config.board, LocalBoardSettings):
                histories[config.board.type] = board
            elif app.state.collaboration:
                histories[config.board.type] = app.state.collaboration
            if app.state.journal:
                histories["rethinkdb" if store else "activity"] = ActivityHistory(app.state.journal)
        app.state.catalog = AgentCatalog(app.state.controls, sources, histories, health=app.state.collaboration)
        app.state.backlog = backlog
        if board and display_factory is HoloStar:
            app.state.display_factory = BacklogScreen if backlog else WorkspaceScreen
        app.state.providers = providers or build_registry(config, board=board, workers=app.state.controls.workers,
                                                          select_asr=config.microphone.active)
        app.state.history_turns = config.history_turns
        app.state.speech_settings = config.speech
        _configure_microphone(app.state, config, profile_path, profile_factory)
        worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="voice") if app.state.microphone else nullcontext()
        with worker as executor:
            app.state.executor = executor
            command = windows_command() if native and app.state.microphone else None
            app.state.devices = await asyncio.to_thread(endpoints, command) if command else None
            app.state.command = command if app.state.devices else None
            async with store.lifetime() if store else nullcontext():
                preload = None
                if native and providers is None and config.speech.preload_cues and app.state.providers.describe().get("speech"):
                    preload = asyncio.create_task(_prepare_cues(app.state.providers, config.speech))
                try:
                    yield
                finally:
                    await app.state.controls.close()
                    if preload:
                        preload.cancel()
                        await asyncio.gather(preload, return_exceptions=True)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    app.state.display_factory = display_factory
    view = "off" if display_factory is None else "board" if start_on_display else "voice"

    def valid(headers):
        host = headers.get("host")
        return host in hosts and headers.get("origin", "http://" + host) == "http://" + host

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        if not valid(request.headers):
            return Response(status_code=403)
        if request.method == "POST" and request.headers.get("x-voice-token") != token:
            return Response(status_code=403)
        reply = await call_next(request)
        # Plotly creates style sheets and checks a data-URI image on startup.
        # Keep scripts, network connections and frames under the existing policy.
        chart_policy = ("style-src-elem 'self' 'unsafe-inline'; img-src 'self' data:; "
                        if app.state.plotly and request.url.path == "/" else "")
        reply.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                              "Content-Security-Policy": "default-src 'self'; connect-src 'self' ws://127.0.0.1:"
                              f"{port} ws://localhost:{port}; frame-ancestors 'none'; frame-src 'none'; "
                              f"{chart_policy}base-uri 'none'; object-src 'none'",
                              "Referrer-Policy": "no-referrer"})
        return reply

    install_dialogue(app, token, valid, busy, packets, _listener, LIMITS["listen"], events)
    install_workspace(app, token)
    install_controls(app, token)

    @app.exception_handler(ProviderError)
    async def unavailable(request: Request, error: ProviderError):
        return JSONResponse({"error": str(error)}, 409 if isinstance(error, Conflict) else 503)

    @app.get("/board/")
    def display_link():
        return RedirectResponse("/#board" if display_factory is not None else "/")

    def render_page(directory: Path, active: str):
        page = (directory / "index.html").read_text(encoding="utf-8")
        header = (CONSOLE / "header.html").read_text(encoding="utf-8")
        header = header.replace(f'id="{active}Nav"', f'id="{active}Nav" aria-current="page"')
        if directory == CONSOLE:
            workspace = (CONSOLE / "holostar.html").read_text(encoding="utf-8") if app.state.board else ""
            page = page.replace("WORKSPACE_TEMPLATE", workspace)
        page = page.replace("APP_HEADER", header).replace("INITIAL_VIEW", view)
        return HTMLResponse(page.replace("VOICE_TOKEN", token))

    @app.get("/")
    def console():
        return render_page(CONSOLE, "board" if view == "board" else "voice")

    @app.get("/profile")
    def page():
        return render_page(UI, "profile")

    @app.get("/assets/{name}")
    def asset(name: str):
        if name == "plotly.min.js" and app.state.plotly:
            from importlib.resources import files
            return FileResponse(files("plotly").joinpath("package_data", name), media_type="text/javascript")
        if name in BOARD_ASSETS or name in {
            "console.js", "console.css", "theme.css", "reactor.js", "prism.svg", "mark.svg", "capture.js",
            "display.js", "display.css", "answer.js", "i18n.js", "system-messages.js",
        }:
            return FileResponse(CONSOLE / name)
        if name == "response.wav" and (OUTPUT / name).is_file():
            return FileResponse(OUTPUT / name, media_type="audio/wav")
        if name in {"live.js", "live.css", "mic.js"}:
            return FileResponse(UI / name)
        return Response(status_code=404)

    @app.get("/api/status")
    def status():
        registry: IRegistry = app.state.providers
        catalog = registry.describe()
        if not app.state.microphone:
            catalog = {**catalog, "asr": {}, "wake": {}, "speaker": {}}
        return dict(microphone=app.state.microphone, activation=app.state.activation,
                    wake_name=app.state.wake_name,
                    profile=app.state.profile.status() if app.state.profile else None,
                    devices=app.state.devices,
                    phrases=PHRASES, limits=LIMITS, busy=busy.locked(),
                    providers=catalog, default_speech=registry.default_speech(),
                    follow_up_seconds=app.state.follow_up_seconds,
                    default_asr=next(iter(catalog.get("asr", {})), None),
                    board=app.state.board is not None,
                    native_workspace=app.state.workspace is not None,
                    collaboration=app.state.collaboration is not None,
                    agent_controls=bool(app.state.controls.targets or app.state.controls.workers
                                        or app.state.controls.directory is not None),
                    local_agents=app.state.controls.directory is not None,
                    agent_monitors=app.state.collaboration is not None,
                    backlog=app.state.backlog is not None,
                    shortcuts=app.state.display_factory.shortcuts if app.state.display_factory else {},
                    reply=(OUTPUT / "response.wav").is_file())

    @app.get("/api/board")
    async def workspace(request: Request, timeline: bool = False):
        if not app.state.board:
            return Response(status_code=404)
        if request.headers.get("x-voice-token") != token:
            return Response(status_code=403)
        if timeline and app.state.workspace is None:
            return await app.state.board.screen()
        return await app.state.board.snapshot()

    @app.get("/api/board/report")
    async def report(request: Request, project: str = ""):
        if not app.state.board:
            return Response(status_code=404)
        if request.headers.get("x-voice-token") != token:
            return Response(status_code=403)
        if app.state.workspace is not None:
            return BoardAnalytics.native_report(await app.state.workspace.page(), project)
        return BoardAnalytics.capture(await app.state.board.snapshot()).report(project)

    @app.post("/api/board/backlog")
    async def enqueue(draft: TaskDraft):
        backlog: IBacklog | None = app.state.backlog
        if backlog is None:
            return Response(status_code=404)
        try:
            await backlog.enqueue(draft)
        except ProviderError as exc:
            return JSONResponse({"error": str(exc)}, status_code=503)
        if isinstance(app.state.board, HoloStarReader):
            app.state.board.invalidate()
        return Response(status_code=204)

    @app.post("/api/warmup")
    async def warmup(speech: str | None = None):
        if warming.locked():
            return JSONResponse({"error": "Прогрев уже идёт."}, 409)
        async with warming:
            start = time.monotonic()
            try:
                provider = app.state.providers.create("speech", speech)
                async with asyncio.timeout(90):
                    async for _ in provider.stream("Готов к работе, сэр."):
                        pass
                return {"ms": round((time.monotonic() - start) * 1000)}
            except ProviderError as exc:
                return JSONResponse({"error": str(exc)}, 503)
            except TimeoutError:
                return JSONResponse({"error": "Прогрев занял больше 90 секунд."}, 504)
            except Exception:
                return JSONResponse({"error": "Ошибка синтеза речи."}, 503)

    @app.post("/api/profile")
    async def settings(request: Request):
        if not app.state.profile:
            return JSONResponse({"error": "Микрофон не настроен."}, 503)
        if busy.locked():
            return JSONResponse({"error": "Сначала остановите запись."}, 409)
        data = await request.json()
        async with busy:
            try:
                if isinstance(data, dict) and data.get("reset") is True:
                    return await asyncio.to_thread(app.state.profile.reset)
                if isinstance(data, dict) and "threshold" in data:
                    return await asyncio.to_thread(app.state.profile.set_threshold, data["threshold"])
                raise ValueError("Неверная настройка.")
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, 400)

    @app.websocket("/listen")
    async def listen(ws: WebSocket):
        if not valid(ws.headers) or not ws.headers.get("origin"):
            return await ws.close(code=1008)
        await ws.accept()
        loop = asyncio.get_running_loop()

        async def run(fn, *args):
            return await loop.run_in_executor(app.state.executor, fn, *args)

        try:
            cfg = await asyncio.wait_for(ws.receive_json(), timeout=5)
            if not isinstance(cfg, dict) or cfg.get("token") != token:
                return await ws.close(code=1008)
            mode, source = cfg.get("mode"), cfg.get("source")
            if mode not in LIMITS or source not in ("windows", "browser"):
                raise ValueError("Неизвестный режим микрофона.")
            command = app.state.command if source == "windows" else None
            if source == "windows" and not command:
                raise ValueError("Захват Windows недоступен. Выберите браузер.")
            if busy.locked():
                raise ValueError("Микрофон занят другой вкладкой.")
            async with busy:
                profile = app.state.profile
                if not app.state.microphone or profile is None:
                    raise ValueError("Микрофон не настроен.")
                info = await run(profile.status)
                if mode != "enroll" and not info["ready"]:
                    raise ValueError("Сначала запишите три образца.")
                if mode == "enroll" and info["count"] >= info["limit"]:
                    raise ValueError("Профиль заполнен.")
                asr = cfg.get("asr")
                stopped = Event()
                async with (
                    open_listener(app.state, _listener, mode, bool(command), asr, stopped) as engine,
                    aclosing(profile_packets(ws.receive, command, engine, stopped)) as blocks,
                ):
                    started = time.monotonic()
                    await ws.send_json(dict(type="ready"))
                    async with asyncio.timeout(LIMITS[mode] + 6):
                        async for block in blocks:
                            if time.monotonic() - started > LIMITS[mode]:
                                break
                            events = await run(engine.feed, block)
                            if stopped.is_set():
                                break
                            for event in events:
                                await ws.send_json(event)
                            if engine.done:
                                break
            await ws.send_json(dict(type="end"))
        except (WebSocketDisconnect, OSError) as exc:
            if isinstance(exc, WebSocketDisconnect):
                return
            with suppress(Exception):
                await ws.send_json(dict(type="error", message="Ошибка устройства. Выберите другой микрофон."))
        except (TimeoutError, ValueError, ProviderError) as exc:
            with suppress(Exception):
                await ws.send_json(dict(type="error", message=str(exc) or "Время записи закончилось."))
        except Exception as exc:
            log.warning("Live session failed (%s)", type(exc).__name__)
            with suppress(Exception):
                await ws.send_json(dict(type="error", message="Ошибка обработки звука. Повторите запись."))
        finally:
            with suppress(Exception):
                await ws.close()

    return app


_view = os.getenv("HOLOSTARK_DISPLAY", "voice")
app = create_app(port=int(os.getenv("LIVE_VOICE_PORT", "8097")),
                 display_factory=None if _view == "off" else HoloStar, start_on_display=_view == "board")
