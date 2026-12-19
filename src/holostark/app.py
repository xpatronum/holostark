"""HoloStark loopback voice server and speaker enrollment lab."""

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
from functools import partial
import logging
import os
from pathlib import Path
import secrets
import time

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse, RedirectResponse, Response

from src.asr.mask import ISpeakerProfile
from src.asr.capture import endpoints, packets, windows_command
from src.asr.live_signal import Listener, PHRASES
from src.asr.voice_profile import VoiceProfile, MODEL as SPEAKER_MODEL
from src.holostark.errors import ProviderError
from src.holostark.display import HoloStar
from src.holostark.events import VoiceEvents
from src.holostark.config import load_config
from src.holostark.registry import build_registry
from src.holostark.launcher.platform import PROJECT, ROOT
from src.holostark.mask import IDisplay, IEventSink, IRegistry
from src.holostark.transport import install_dialogue

UI = PROJECT / "src/asr/live_ui"
CONSOLE = PROJECT / "src/holostark/ui"
OUTPUT = ROOT / "outputs/live_voice"
LIMITS = {"enroll": 25, "listen": 120, "noise": 20}
log = logging.getLogger("uvicorn.error")


def create_app(profile_path=None, port=8097, native=True, providers: IRegistry | None = None,
               events: Callable[[], IEventSink] = VoiceEvents,
               profile_factory: Callable[[Path], ISpeakerProfile] | None = None,
               display_factory: type[IDisplay] | None = HoloStar,
               start_on_display: bool = False):
    token = secrets.token_urlsafe(32)
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    busy = asyncio.Lock()
    warming = asyncio.Lock()
    path = profile_path or OUTPUT / "profile.json"

    @asynccontextmanager
    async def lifespan(app):
        config = load_config()
        app.state.providers = providers or build_registry(config)
        # Only server configuration can choose the detector. Create it on the mic worker.
        app.state.wake_factory = (partial(app.state.providers.create, "wake")
                                  if app.state.providers.describe().get("wake") else None)
        app.state.history_turns = config.history_turns
        app.state.speech_settings = config.speech
        enable_mic = os.getenv("HOLOSTARK_MIC", "auto") != "off" and (
            config.microphone.enabled and (
                profile_factory is not None or profile_path is not None or SPEAKER_MODEL.is_file()
            )
        )
        if enable_mic and profile_factory is None:
            try:
                import torch
                import onnxruntime
                import torchaudio
                torch.set_num_threads(2)
            except (ImportError, OSError):
                log.warning("Microphone dependencies unavailable. Starting in text mode.")
                enable_mic = False
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="voice") as executor:
            app.state.executor = executor
            app.state.profile = (profile_factory or VoiceProfile)(path) if enable_mic else None
            command = windows_command() if native and enable_mic else None
            app.state.devices = await asyncio.to_thread(endpoints, command)
            app.state.command = command if app.state.devices else None
            yield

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
        reply.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                              "Content-Security-Policy": "default-src 'self'; connect-src 'self' ws://127.0.0.1:"
                              f"{port} ws://localhost:{port}; frame-ancestors 'none'; frame-src 'none'; "
                              "base-uri 'none'; object-src 'none'",
                              "Referrer-Policy": "no-referrer"})
        return reply

    install_dialogue(app, token, valid, busy, packets, Listener, LIMITS["listen"], events)

    @app.get("/board/")
    def display_link():
        return RedirectResponse("/#board" if display_factory is not None else "/")

    @app.get("/")
    def console():
        page = (CONSOLE / "index.html").read_text(encoding="utf-8")
        return HTMLResponse(page.replace("VOICE_TOKEN", token).replace("INITIAL_VIEW", view))

    @app.get("/profile")
    def page():
        return HTMLResponse((UI / "index.html").read_text(encoding="utf-8").replace("VOICE_TOKEN", token))

    @app.get("/assets/{name}")
    def asset(name: str):
        if name in {"console.js", "console.css", "reactor.js", "mark.svg", "capture.js",
                    "display.js", "display.css"}:
            return FileResponse(CONSOLE / name)
        if name == "response.wav" and (OUTPUT / name).is_file():
            return FileResponse(OUTPUT / name, media_type="audio/wav")
        if name in {"live.js", "live.css", "mic.js"}:
            return FileResponse(UI / name)
        return Response(status_code=404)

    @app.get("/api/status")
    def status():
        return dict(profile=app.state.profile.status() if app.state.profile else None,
                    devices=app.state.devices,
                    phrases=PHRASES, limits=LIMITS, busy=busy.locked(),
                    providers=app.state.providers.describe(),
                    shortcuts=display_factory.shortcuts if display_factory is not None else {},
                    reply=(OUTPUT / "response.wav").is_file())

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
                    return app.state.profile.reset()
                if isinstance(data, dict) and "threshold" in data:
                    return app.state.profile.set_threshold(data["threshold"])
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
                if not profile:
                    raise ValueError("Микрофон не настроен.")
                info = profile.status()
                if mode != "enroll" and not info["ready"]:
                    raise ValueError("Сначала запишите три образца.")
                if mode == "enroll" and info["count"] >= info["limit"]:
                    raise ValueError("Профиль заполнен.")
                listener = partial(Listener, wake_factory=app.state.wake_factory)
                engine = await run(listener, profile, mode, bool(command))
                iterator = packets(ws.receive, command)
                started = time.monotonic()
                try:
                    await ws.send_json(dict(type="ready"))
                    async with asyncio.timeout(LIMITS[mode] + 6):
                        async for block in iterator:
                            if time.monotonic() - started > LIMITS[mode]:
                                break
                            events = await run(engine.feed, block)
                            for event in events:
                                await ws.send_json(event)
                            if engine.done:
                                break
                finally:
                    await iterator.aclose()
                    await run(engine.close)
            await ws.send_json(dict(type="end"))
        except (WebSocketDisconnect, OSError) as exc:
            if isinstance(exc, WebSocketDisconnect):
                return
            with suppress(Exception):
                await ws.send_json(dict(type="error", message="Ошибка устройства. Выберите другой микрофон."))
        except (TimeoutError, ValueError) as exc:
            with suppress(Exception):
                await ws.send_json(dict(type="error", message=str(exc) or "Время записи закончилось."))
        except Exception:
            log.exception("Live session failed")
            with suppress(Exception):
                await ws.send_json(dict(type="error", message="Ошибка обработки звука. Повторите запись."))
        finally:
            with suppress(Exception):
                await ws.close()

    return app


_view = os.getenv("HOLOSTARK_DISPLAY", "voice")
app = create_app(port=int(os.getenv("LIVE_VOICE_PORT", "8097")),
                 display_factory=None if _view == "off" else HoloStar, start_on_display=_view == "board")
