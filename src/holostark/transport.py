"""Authenticated, same-origin WebSocket. The browser never decides speaker matches."""
import asyncio
from contextlib import ExitStack, aclosing, asynccontextmanager, suppress
from functools import partial
import json
from threading import Event

from fastapi import WebSocket, WebSocketDisconnect

from .commands import is_call, words
from .display import HoloStar
from .mask import IRegistry
from .errors import ProviderError
from .conversation import Conversation, VoiceAction


@asynccontextmanager
async def open_listener(state, listener, mode, native, asr, stopped: Event):
    """Serialize construction, audio and cleanup on the dedicated single worker."""
    loop = asyncio.get_running_loop()
    resources = ExitStack()

    def create():
        engine = listener(state.profile, mode, native, partial(state.providers.create, "asr", asr),
                          wake_factory=state.wake_factory, wake_name=state.wake_name,
                          minimum_db=state.minimum_db, stopped=stopped)
        resources.callback(engine.close)
        return engine

    try:
        yield await loop.run_in_executor(state.executor, create)
    finally:
        # Cancelling the coroutine cannot stop synchronous calls already on the
        # wire. Block any subsequent upload, even if a detector returns a hit.
        stopped.set()
        close = state.executor.submit(resources.close)
        if not asyncio.current_task().cancelling():
            await asyncio.wrap_future(close)


class Microphone:
    def __init__(self, app, socket, busy, packets, listener, conversation, asr, limit):
        self.app, self.socket, self.busy = app, socket, busy
        self.packets, self.listener, self.conversation = packets, listener, conversation
        self.limit, self.asr = limit, asr
        self.task = None
        self.engine = None
        self.stopped = Event()
        self.ack_pending = False
        self.source = None
        self.queue = asyncio.Queue(maxsize=18)

    async def stop(self):
        self.conversation.window.close()
        if self.task:
            self.stopped.set()
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
            # A task cancelled before its first instruction never reaches finally.
            await self._acknowledge_mute()

    async def _acknowledge_mute(self):
        if self.ack_pending:
            with suppress(WebSocketDisconnect, OSError, RuntimeError):
                await self.socket.send_json({"type": "muted"})
            self.ack_pending = False

    def start(self, source):
        if self.listening:
            raise ProviderError("Микрофон уже включён.")
        if source not in ("windows", "browser"):
            raise ProviderError("Неизвестный источник.")
        self.stopped = Event()
        self.ack_pending = True
        self.source = source
        self.queue = asyncio.Queue(maxsize=18)
        self.task = asyncio.create_task(self._run())

    @property
    def listening(self):
        return self.task is not None and not self.task.done()

    def feed(self, data):
        if not self.listening or self.source != "browser":
            return
        # Skip new browser frames while a synchronous provider is processing
        # the previous phrase. Never queue another command during that call.
        if getattr(self.engine, "processing", False):
            return
        if self.queue.full():
            raise ProviderError("Микрофон перегружен. Повторите запись.")
        self.queue.put_nowait({"type": "websocket.receive", "bytes": data})

    async def _route(self, event, continuing: bool):
        if event["type"] != "result":
            return await self.socket.send_json(event)
        state = self.app.state
        if event.get("matched") is False or (state.profile is not None and event.get("matched") is not True):
            return
        text = event["text"]
        tokens = words(text)
        addressed = bool(state.wake_name and is_call(text, state.wake_name))
        manual = state.activation == "manual" and bool(event.get("manual"))
        wake = bool(event.get("wake") and (state.activation == "wake" or addressed))
        follow_up = bool(continuing and event.get("follow_up") and tokens and not wake)
        event.update(wake=wake, follow_up=follow_up)
        if not tokens or not (wake or follow_up or manual):
            return await self.socket.send_json(event)
        command = tokens[len(words(state.wake_name)):] if wake and addressed else tokens
        action = VoiceAction.classify(command, active=continuing or self.conversation.busy)
        window = self.conversation.window
        event["follow_up_seconds"] = 0 if action is VoiceAction.STOP else window.renew()
        event["awaiting_command"] = action is VoiceAction.WAKE
        await self.socket.send_json(event)
        if action in (VoiceAction.STOP, VoiceAction.PAUSE):
            await self.conversation.cancel(keep_listening=action is VoiceAction.PAUSE)
        else:
            await self.conversation.ask(text, spoken=True, acknowledge=event["awaiting_command"])

    async def _run(self):
        send = self.socket.send_json
        state = self.app.state
        loop = asyncio.get_running_loop()

        async def run(fn, *args):
            return await loop.run_in_executor(state.executor, fn, *args)

        try:
            if self.busy.locked():
                raise ProviderError("Микрофон занят другой вкладкой.")
            async with self.busy:
                if not state.microphone:
                    raise ProviderError("Микрофон не настроен.")
                if state.profile is not None and not (await run(state.profile.status))["ready"]:
                    raise ProviderError("Сначала запишите три образца в профиле.")
                command = state.command if self.source == "windows" else None
                if self.source == "windows" and not command:
                    raise ProviderError("Захват Windows недоступен. Выберите браузер.")
                async with (
                    open_listener(state, self.listener, "dialogue", bool(command), self.asr, self.stopped) as engine,
                    aclosing(self.packets(self.queue.get, command)) as blocks,
                ):
                    self.engine = engine
                    await send({"type": "listening", "seconds": self.limit})
                    async with asyncio.timeout(self.limit):
                        window = self.conversation.window
                        async for block in blocks:
                            generation, continuing = window.generation, window.active
                            for event in await run(engine.feed, block, continuing):
                                if generation == window.generation:
                                    await self._route(event, continuing)
                            if getattr(engine, "done", False):
                                break
        except TimeoutError:
            await send({"type": "notice", "message": "Время прослушивания истекло."})
        except Exception as exc:
            await send({"type": "notice", "message": str(exc) if isinstance(exc, ProviderError)
                        else "Проверьте доступ к микрофону и модель распознавания."})
        finally:
            self.engine = None
            self.conversation.window.close()
            await self._acknowledge_mute()


class DialogueSession:
    """Route commands and keep audio changes local to this connection."""

    def __init__(self, chat: Conversation, mic: Microphone, providers: IRegistry):
        self.chat, self.mic, self.providers = chat, mic, providers

    def select_provider(self, kind, key):
        if self.mic.listening or self.chat.busy:
            raise ProviderError("Сначала выключите микрофон и дождитесь завершения ответа.")
        if kind == "speech" and key == "off":
            self.chat.set_speech(None)
        elif (kind not in ("asr", "speech") or not isinstance(key, str)
              or key not in self.providers.describe().get(kind, {})):
            raise ProviderError("Неизвестный провайдер.")
        elif kind == "asr" and not self.mic.app.state.microphone:
            raise ProviderError("Микрофон не настроен.")
        elif kind == "speech":
            self.chat.set_speech(self.providers.create("speech", key))
        else:
            # Create the recognizer on the microphone worker only when listening.
            self.mic.asr = key

    async def handle(self, request):
        kind = request.get("type") if isinstance(request, dict) else None
        if kind == "ask":
            await self.chat.ask(request.get("text"))
        elif kind == "cancel":
            await self.chat.cancel()
        elif kind == "mic":
            self.mic.start(request.get("source"))
        elif kind == "mute":
            await self.mic.stop()
        elif kind == "reset":
            await self.chat.reset()
        elif kind == "provider":
            try:
                self.select_provider(request.get("kind"), request.get("key"))
            except ProviderError as exc:
                await self.chat.socket.send_json({"type": "provider", "message": str(exc)})
            else:
                await self.chat.socket.send_json({"type": "provider", "kind": request["kind"], "key": request["key"]})
        else:
            raise ProviderError("Неизвестная команда.")


def install_dialogue(app, token, valid, busy, packets, listener, limit, events):
    @app.websocket("/dialogue")
    async def dialogue(ws: WebSocket):
        if not valid(ws.headers) or not ws.headers.get("origin"):
            return await ws.close(code=1008)
        await ws.accept()
        chat = mic = None
        try:
            cfg = await asyncio.wait_for(ws.receive_json(), 5)
            if not isinstance(cfg, dict) or cfg.get("token") != token:
                return await ws.close(code=1008)
            display = app.state.display_factory(ws) if app.state.display_factory is not None else None
            if isinstance(display, HoloStar):
                display.wake_name = app.state.wake_name
            providers: IRegistry = app.state.providers
            speech = cfg.get("speech")
            if speech is None:
                speech = await asyncio.to_thread(providers.default_speech)
            voice = None
            speech_error = None
            if speech != "off":
                try:
                    voice = providers.create("speech", speech)
                except ProviderError as exc:
                    speech_error = str(exc)
            harness = providers.create("harness", cfg.get("harness", cfg.get("text")))
            chat = Conversation(ws, harness, voice, events(), app.state.history_turns,
                                speech_settings=app.state.speech_settings,
                                follow_up_seconds=app.state.follow_up_seconds)
            # The profile lab keeps its own bounded recording timer.
            mic = Microphone(app, ws, busy, packets, listener, chat, cfg.get("asr"),
                             None if chat.window.seconds else limit)
            session = DialogueSession(chat, mic, providers)
            ready = {"type": "ready", "capabilities": harness.capabilities()}
            if speech_error:
                ready.update(speech="off", message=speech_error)
            await ws.send_json(ready)
            chat.display = display
            while True:
                message = await ws.receive()
                if message["type"] == "websocket.disconnect":
                    return
                if message.get("bytes") is not None:
                    try:
                        mic.feed(message["bytes"])
                    except ProviderError as exc:
                        await mic.stop()
                        await ws.send_json({"type": "notice", "message": str(exc)})
                    continue
                await session.handle(json.loads(message["text"]))
        except (WebSocketDisconnect, OSError):
            pass
        except (ValueError, KeyError, TimeoutError, ProviderError) as exc:
            with suppress(WebSocketDisconnect, OSError, RuntimeError):
                await ws.send_json({"type": "error", "message": str(exc) if isinstance(exc, ProviderError)
                                    else "Ошибка соединения. Обновите страницу."})
        finally:
            if mic:
                await mic.stop()
            if chat:
                await chat.close()
            with suppress(WebSocketDisconnect, OSError, RuntimeError):
                await ws.close()
