"""Authenticated, same-origin WebSocket. The browser never decides speaker matches."""
import asyncio
from contextlib import suppress
import json

from fastapi import WebSocket, WebSocketDisconnect

from src.asr.live_signal import is_call, words
from .mask import IRegistry
from .errors import ProviderError
from .conversation import Conversation


class Microphone:
    def __init__(self, app, socket, busy, packets, listener, conversation, asr, limit):
        self.app, self.socket, self.busy = app, socket, busy
        self.packets, self.listener, self.conversation = packets, listener, conversation
        self.limit, self.asr = limit, asr
        self.task = None
        self.source = None
        self.queue = asyncio.Queue(maxsize=18)

    async def stop(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None

    def start(self, source):
        if self.task and not self.task.done():
            raise ProviderError("Микрофон уже включён.")
        if source not in ("windows", "browser"):
            raise ProviderError("Неизвестный источник.")
        self.source = source
        self.queue = asyncio.Queue(maxsize=18)
        self.task = asyncio.create_task(self._run())

    def feed(self, data):
        if not self.task or self.task.done() or self.source != "browser":
            return
        if self.queue.full():
            raise ProviderError("Микрофон перегружен. Повторите запись.")
        self.queue.put_nowait({"type": "websocket.receive", "bytes": data})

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
                if not state.profile:
                    raise ProviderError("Микрофон не настроен.")
                if not state.profile.status()["ready"]:
                    raise ProviderError("Сначала запишите три образца в профиле.")
                command = state.command if self.source == "windows" else None
                if self.source == "windows" and not command:
                    raise ProviderError("Захват Windows недоступен. Выберите браузер.")
                engine = await run(self.listener, state.profile, "dialogue", bool(command),
                                   lambda: state.providers.create("asr", self.asr))
                iterator = self.packets(self.queue.get, command)
                try:
                    await send({"type": "listening", "seconds": self.limit})
                    async with asyncio.timeout(self.limit):
                        async for block in iterator:
                            for event in await run(engine.feed, block):
                                await send(event)
                                if (event["type"] == "result" and event.get("matched")
                                        and event.get("wake") and is_call(event["text"])):
                                    if words(event["text"])[1:] in (["стоп"], ["замолчи"], ["отмена"], ["stop"]):
                                        await self.conversation.cancel()
                                    else:
                                        await self.conversation.ask(event["text"])
                finally:
                    await iterator.aclose()
                    await run(engine.close)
        except TimeoutError:
            await send({"type": "notice", "message": "Время прослушивания истекло."})
        except Exception as exc:
            await send({"type": "notice", "message": str(exc) if isinstance(exc, ProviderError)
                        else "Проверьте доступ к микрофону и модель распознавания."})
        finally:
            with suppress(OSError, RuntimeError):
                await send({"type": "muted"})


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
            chat = Conversation(ws, harness, voice, events(), app.state.history_turns)
            mic = Microphone(app, ws, busy, packets, listener, chat, cfg.get("asr"), limit)
            await ws.send_json({"type": "ready"})
            chat.display = display
            while True:
                message = await ws.receive()
                if message["type"] == "websocket.disconnect":
                    return
                if message.get("bytes") is not None:
                    mic.feed(message["bytes"])
                    continue
                request = json.loads(message["text"])
                kind = request.get("type") if isinstance(request, dict) else None
                if kind == "ask":
                    await chat.ask(request.get("text"))
                elif kind == "cancel":
                    await chat.cancel()
                elif kind == "mic":
                    mic.start(request.get("source"))
                elif kind == "mute":
                    await mic.stop()
                elif kind == "reset":
                    await chat.reset()
                else:
                    raise ProviderError("Неизвестная команда.")
        except (WebSocketDisconnect, OSError):
            pass
        except (ValueError, KeyError, TimeoutError, ProviderError) as exc:
            with suppress(OSError, RuntimeError):
                await ws.send_json({"type": "error", "message": str(exc) if isinstance(exc, ProviderError)
                                    else "Ошибка соединения. Обновите страницу."})
        finally:
            if mic:
                await mic.stop()
            if chat:
                await chat.close()
            with suppress(OSError, RuntimeError):
                await ws.close()
