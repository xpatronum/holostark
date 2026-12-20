"""One microphone utterance for all registered wake detectors. No ASR or assistant."""
import asyncio
from collections import deque
from contextlib import ExitStack, aclosing, suppress

from fastapi import WebSocket, WebSocketDisconnect
import numpy as np

from src.asr.capture import packets
from src.asr.live_signal import Echo, FRAME, RATE, VoiceActivity, level_db
from src.asr.wakeword import WakePrefix
from .errors import ProviderError

TRIAL_SECONDS = 10


class WakeTrial:
    """Share the capture path and the utterance boundary across providers."""

    def __init__(self, providers, native):
        self.vad = VoiceActivity()
        self.pending = np.empty(0, np.float32)
        self.history = deque(maxlen=10)
        self.voiced = self.quiet = self.frames = self.samples = 0
        self.detectors = {}
        with ExitStack() as stack:
            self.echo = Echo() if native else None
            if self.echo:
                stack.callback(self.echo.close)
            for key in providers.describe()["wake"]:
                detector = providers.create("wake", key)
                stack.callback(detector.close)
                self.detectors[key] = WakePrefix(detector, echo_cancelled=native)
            self._resources = stack.pop_all()

    def close(self):
        self._resources.close()

    def feed(self, pcm):
        if self.echo:
            samples, _ = self.echo.apply(pcm)
        else:
            samples = np.frombuffer(pcm, "<i2").astype(np.float32) / 32768
        self.samples += len(samples)
        if self.samples > TRIAL_SECONDS * RATE:
            raise TimeoutError
        data = np.concatenate((self.pending, samples))
        end = len(data) - len(data) % FRAME
        self.pending = data[end:].copy()
        for frame in data[:end].reshape(-1, FRAME):
            probability = self.vad(frame)
            if not self.frames:
                self.history.append(frame)
                self.voiced = self.voiced + 1 if probability >= .4 else 0
                if self.voiced < 3:
                    continue
                onset = np.concatenate(self.history)
                self.frames = len(self.history)
                for detector in self.detectors.values():
                    detector.start(onset)
            else:
                self.frames += 1
                self.quiet = self.quiet + 1 if probability < .32 else 0
                for detector in self.detectors.values():
                    detector.push(frame)
            if self.quiet >= 18 or self.frames * FRAME >= RATE * 4:
                return dict(type="comparison", seconds=round((self.frames - self.quiet) * FRAME / RATE, 2),
                            hits={key: detector.finish() for key, detector in self.detectors.items()})
        return dict(type="meter", db=level_db(samples), speech=bool(self.frames))


def install_comparison(app, token, valid, busy):
    @app.websocket("/compare-wake")
    async def compare(ws: WebSocket):
        if not ws.headers.get("origin") or not valid(ws.headers):
            return await ws.close(code=1008)
        await ws.accept()
        state = app.state
        loop = asyncio.get_running_loop()

        def run(fn, *args):
            return loop.run_in_executor(state.executor, fn, *args)

        try:
            cfg = await asyncio.wait_for(ws.receive_json(), 5)
            if not isinstance(cfg, dict) or cfg.get("token") != token:
                return
            source = cfg.get("source")
            if source not in ("windows", "browser"):
                raise ProviderError("Неизвестный источник.")
            command = state.command if source == "windows" else None
            if source == "windows" and not command:
                raise ProviderError("Захват Windows недоступен. Выберите браузер.")
            if not state.microphone or len(state.providers.describe().get("wake", {})) < 2:
                raise ProviderError("Для сравнения нужны микрофон и два детектора.")
            if busy.locked():
                raise ProviderError("Выключите микрофон ассистента перед сравнением.")
            async with busy:
                opening = run(WakeTrial, state.providers, bool(command))
                try:
                    trial = await asyncio.shield(opening)
                except asyncio.CancelledError:
                    trial = await opening
                    await run(trial.close)
                    raise
                try:
                    await ws.send_json(dict(type="listening", seconds=TRIAL_SECONDS))
                    async with aclosing(packets(ws.receive, command)) as stream, asyncio.timeout(TRIAL_SECONDS):
                        async for block in stream:
                            event = await run(trial.feed, block)
                            if event["type"] == "comparison":
                                break
                            await ws.send_json(event)
                        else:
                            return
                finally:
                    await run(trial.close)
            # Release capture before allowing the next trial to start.
            await ws.send_json(event)
        except WebSocketDisconnect:
            return
        except Exception as exc:
            message = "Ошибка сравнения. Проверьте микрофон и модели."
            if isinstance(exc, TimeoutError):
                message = "Не услышал фразу. Повторите попытку."
            elif isinstance(exc, ProviderError):
                message = str(exc)
            with suppress(WebSocketDisconnect, OSError, RuntimeError):
                await ws.send_json(dict(type="error", message=message))
        finally:
            with suppress(OSError, RuntimeError):
                await ws.close()
