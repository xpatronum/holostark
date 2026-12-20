"""Authenticated, same-origin WebSocket. The browser never decides speaker matches."""
import asyncio
from contextlib import aclosing, suppress
from functools import partial
import json
import time

from fastapi import WebSocket, WebSocketDisconnect

from src.asr.capture import CaptureInterrupted
from src.asr.live_signal import canonical_call, words
from .mask import IRegistry
from .errors import ProviderError
from .conversation import Conversation, VoiceAction


class Microphone:
    def __init__(self, app, socket, busy, packets, listener, conversation, asr, limit=None):
        self.app, self.socket, self.busy = app, socket, busy
        self.packets, self.listener, self.conversation = packets, listener, conversation
        self.asr = asr
        self.mic_id = None
        self.task = None
        self.source = None
        self.window = conversation.window
        self.limit = limit
        self.wake = None

    async def stop(self, mic_id=None):
        if mic_id is not None and mic_id != self.mic_id:
            return
        self.window.close()
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None

    @property
    def listening(self):
        return self.task is not None and not self.task.done()

    def start(self, source, mic_id=None, wake=None):
        if self.listening:
            raise ProviderError("Микрофон уже включён.")
        if source not in ("windows", "browser"):
            raise ProviderError("Неизвестный источник.")
        if mic_id is not None and not (type(mic_id) is int or isinstance(mic_id, str) and len(mic_id) <= 128):
            raise ProviderError("Некорректный идентификатор микрофона.")
        if wake is not None and (not isinstance(wake, str) or wake not in self.app.state.providers.describe()["wake"]):
            raise ProviderError("Неизвестный детектор обращения.")
        self.source, self.mic_id, self.wake = source, mic_id, wake
        self.window.close()
        # Roughly five seconds of browser audio, including short ASR or harness stalls.
        self.queue = asyncio.Queue(maxsize=64)
        self.gap = False
        self.task = asyncio.create_task(self._run())

    def feed(self, data):
        if not self.listening or self.source != "browser":
            return
        self._enqueue(data)

    def _enqueue(self, data):
        if self.queue.full():
            # A gap must never concatenate parts of two unrelated commands.
            while not self.queue.empty():
                self.queue.get_nowait()
            self.window.close()
            self.gap = True
        self.queue.put_nowait((time.monotonic(), data))

    async def _blocks(self, command):
        # Timestamp both sources before ASR. A stalled recognition pass must
        # not move a buffered piece of the previous answer into the window.
        if not command:
            received_at = 0.

            async def receive():
                nonlocal received_at
                received_at, data = await self.queue.get()
                return {"type": "websocket.receive", "bytes": data}

            async with aclosing(self.packets(receive, None)) as stream:
                async for block in stream:
                    yield received_at, block
            return

        async def capture():
            try:
                async with aclosing(self.packets(asyncio.Event().wait, command)) as stream:
                    async for block in stream:
                        self._enqueue(block)
            except Exception as exc:
                self._enqueue(exc)
            else:
                self._enqueue(None)

        reader = asyncio.create_task(capture())
        try:
            while True:
                received_at, block = await self.queue.get()
                if isinstance(block, Exception):
                    raise block
                if block is None:
                    return
                yield received_at, block
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)

    async def _send(self, event):
        if self.mic_id is not None:
            event = dict(event, mic_id=self.mic_id)
        await self.socket.send_json(event)

    async def played(self, playback_id):
        if self.conversation.played(playback_id) and self.listening:
            await self._send({"type": "follow_up", "seconds": self.window.seconds})

    async def _route(self, event, continuing):
        if event["type"] != "result":
            return await self._send(event)
        if self.app.state.speaker_verification and not event.get("matched"):
            return
        ticket = event.pop("_follow_up", None)
        interrupt_id = event.pop("_interrupt_id", None)
        control = event.pop("_interrupt_text", None)
        if ticket is not None and ticket != self.window.ticket:
            return
        # The UI also stops queued playback on a named result. Do not send
        # a stale control even though cancel() checks ownership under lock.
        if interrupt_id is not None and not self.conversation.owns_turn(interrupt_id):
            return
        text = event["text"]
        named = canonical_call(text) if event.get("wake") else None
        wake = bool(named)
        tokens = words(control or text)
        eligible = ticket is not None if self.conversation.playback_ack else continuing
        follow_up = bool(eligible and event.get("follow_up") and tokens and not wake)
        event.update(wake=wake, follow_up=follow_up)
        if not (wake or follow_up or interrupt_id):
            return await self._send(event)
        command = tokens[1:] if wake else tokens
        action = VoiceAction.classify(command, active=bool(interrupt_id or eligible or self.conversation.busy))
        if interrupt_id and action not in (VoiceAction.STOP, VoiceAction.PAUSE):
            return
        immediate = not self.conversation.playback_ack and action is not VoiceAction.STOP
        event["follow_up_seconds"] = self.window.renew() if immediate else 0
        event["awaiting_command"] = action is VoiceAction.WAKE
        generation = self.window.generation
        await self._send(event)
        if self.window.generation != generation:
            return
        if action in (VoiceAction.STOP, VoiceAction.PAUSE):
            await self.conversation.cancel(keep_listening=action is VoiceAction.PAUSE, turn_id=interrupt_id)
        else:
            await self.conversation.ask(named or text, spoken=True, acknowledge=event["awaiting_command"])

    async def _run(self):
        send = self._send
        retryable = False
        state = self.app.state
        loop = asyncio.get_running_loop()

        async def run(fn, *args):
            return await loop.run_in_executor(state.executor, fn, *args)

        try:
            if self.busy.locked():
                raise ProviderError("Микрофон занят другой вкладкой.")
            async with self.busy:
                verify = state.speaker_verification
                if state.profile is None and (verify or not state.microphone):
                    raise ProviderError("Микрофон не настроен.")
                if verify and not state.profile.status()["ready"]:
                    raise ProviderError("Сначала запишите три образца в профиле.")
                command = state.command if self.source == "windows" else None
                if self.source == "windows" and not command:
                    raise ProviderError("Захват Windows недоступен. Выберите браузер.")

                factory = (partial(state.providers.create, "wake", self.wake)
                           if self.wake is not None else state.wake_factory)
                listener = partial(self.listener, wake_factory=factory)

                async def open_listener():
                    # A stop during model startup cannot cancel a running executor call.
                    opening = loop.run_in_executor(state.executor, listener, state.profile if verify else None,
                                                   "dialogue", bool(command),
                                                   lambda: state.providers.create("asr", self.asr))
                    try:
                        return await asyncio.shield(opening)
                    except asyncio.CancelledError:
                        opened = await opening
                        await run(opened.close)
                        raise

                engine = await open_listener()
                iterator = self._blocks(command)
                try:
                    await send({"type": "listening", "seconds": self.limit})
                    async with asyncio.timeout(self.limit):
                        async for received_at, block in iterator:
                            if self.gap:
                                self.gap = False
                                previous, engine = engine, None
                                await run(previous.close)
                                await send({"type": "notice", "message": "Пропуск звука. Повторите команду.",
                                            "reset_follow_up": True})
                                engine = await open_listener()
                            generation = self.window.generation
                            if self.conversation.playback_ack:
                                continuing = self.window.at(received_at)
                                turn = self.conversation.interruptible_at(received_at)
                                events = await run(engine.feed, block, continuing, turn)
                            else:
                                continuing = self.window.active
                                events = await run(engine.feed, block, continuing)
                            for event in events:
                                if generation != self.window.generation and event["type"] == "result":
                                    continue
                                await self._route(event, continuing)
                                if asyncio.current_task().cancelling():
                                    return
                finally:
                    try:
                        await iterator.aclose()
                    finally:
                        if engine is not None:
                            await run(engine.close)
        except TimeoutError:
            await send({"type": "notice", "message": "Время прослушивания истекло."})
        except CaptureInterrupted as exc:
            retryable = True
            await send({"type": "notice", "message": str(exc)})
        except Exception as exc:
            await send({"type": "notice", "message": str(exc) if isinstance(exc, ProviderError)
                        else "Проверьте доступ к микрофону и модель распознавания."})
        finally:
            self.window.close()
            with suppress(WebSocketDisconnect, OSError, RuntimeError):
                await send({"type": "muted", "retryable": retryable})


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
              or key not in self.providers.describe()[kind]):
            raise ProviderError("Неизвестный провайдер.")
        elif kind == "speech":
            voice = self.providers.create("speech", key)
            warmup = self.mic.app.state.warmup
            self.chat.set_speech(warmup.for_playback(voice))
            warmup.start(voice)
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
            self.mic.start(request.get("source"), request.get("mic_id"), request.get("wake"))
            if self.chat.speech:
                with suppress(Exception):
                    self.chat.speech.begin_turn()
        elif kind == "mute":
            await self.mic.stop(request.get("mic_id"))
        elif kind == "played":
            await self.mic.played(request.get("playback_id"))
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
            providers: IRegistry = app.state.providers
            speech = cfg.get("speech")
            voice = None if speech == "off" else providers.create("speech", speech)
            harness = providers.create("harness", cfg.get("harness", cfg.get("text")))
            playback_ack = cfg.get("playback_ack") is True
            seconds = app.state.voice.follow_up_seconds
            if not playback_ack and not app.state.speaker_verification:
                # A legacy client cannot establish when its loudspeaker is silent.
                seconds = 0
            warmup = app.state.warmup
            chat = Conversation(ws, harness, warmup.for_playback(voice), events(), app.state.history_turns,
                                speech_settings=app.state.speech_settings,
                                follow_up_seconds=seconds, playback_ack=playback_ack)
            # The profile lab keeps its own bounded recording timer.
            mic = Microphone(app, ws, busy, packets, listener, chat, cfg.get("asr"),
                             None if chat.window.seconds or not app.state.speaker_verification else limit)
            session = DialogueSession(chat, mic, providers)
            ready = {"type": "ready", "capabilities": harness.capabilities()}
            if status := warmup.start(voice):
                ready["warmup"] = status
            await ws.send_json(ready)
            chat.display = display
            while True:
                message = await ws.receive()
                if message["type"] == "websocket.disconnect":
                    return
                if message.get("bytes") is not None:
                    mic.feed(message["bytes"])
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
