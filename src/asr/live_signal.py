"""Frame-level AEC, speech boundaries and speaker-gated recognition at 16 kHz."""

from collections import deque
from collections.abc import Callable
from contextlib import ExitStack
import ctypes as ct
from difflib import SequenceMatcher
from threading import Event

import numpy as np

from src.holostark.commands import PHRASES, is_call, words
from src.holostark.launcher.capture import speex_library

from .mask import IRecognitionProvider, ISpeakerProfile, IWakeDetector
from .wakeword import WakePrefix

RATE = 16000
FRAME = 512


def prompt_matches(prompt, text):
    return SequenceMatcher(None, words(prompt), words(text)).ratio() >= 0.6


def level_db(samples):
    return round(10 * np.log10(max(1e-10, float(np.mean(np.square(samples, dtype=np.float64))))), 1)


class Echo:
    """Process aligned mic and render frames in 10 ms blocks. Keep state between phrases."""

    def __init__(self):
        lib = self.lib = ct.CDLL(str(speex_library()))
        ptr = ct.c_void_p
        lib.speex_echo_state_init.argtypes = [ct.c_int, ct.c_int]
        lib.speex_echo_state_init.restype = ptr
        lib.speex_echo_ctl.argtypes = [ptr, ct.c_int, ptr]
        lib.speex_echo_cancellation.argtypes = [ptr] * 4
        lib.speex_echo_cancellation.restype = None
        lib.speex_echo_state_destroy.argtypes = [ptr]
        lib.speex_echo_state_destroy.restype = None
        self.state = lib.speex_echo_state_init(160, 3200)
        if not self.state or lib.speex_echo_ctl(self.state, 24, ct.byref(ct.c_int(RATE))):
            self.close()
            raise RuntimeError("Не удалось запустить эхоподавление")

    def apply(self, pcm):
        if not pcm or len(pcm) % 640:
            raise ValueError("Неполный блок звука Windows.")
        mic, ref = np.frombuffer(pcm, "<i2").reshape(-1, 2).T.copy()
        clean = np.empty_like(mic)
        for offset in range(0, mic.nbytes, 320):
            self.lib.speex_echo_cancellation(self.state, mic.ctypes.data + offset,
                                            ref.ctypes.data + offset, clean.ctypes.data + offset)
        return clean.astype(np.float32) / 32768, level_db(ref / 32768.0)

    def close(self):
        if self.state:
            self.lib.speex_echo_state_destroy(self.state)
            self.state = None


class VoiceActivity:
    """Local RMS gate. Remove DC and let Listener debounce onset and silence."""

    def __init__(self, minimum_db: float):
        self.minimum = 10 ** (minimum_db / 20)

    def __call__(self, frame):
        return bool(np.std(frame) >= self.minimum)


class Listener:
    """One bounded recording session. No transcript or microphone audio is written."""

    def __init__(self, profile: ISpeakerProfile | None, mode: str, native: bool,
                 recognizer: Callable[[], IRecognitionProvider], *,
                 wake_factory: Callable[[], IWakeDetector] | None = None,
                 wake_name: str | None = None, minimum_db: float = -44, stopped: Event | None = None):
        if mode != "dialogue" and profile is None:
            raise ValueError("Микрофон не настроен.")
        self.stopped = stopped or Event()
        self.profile = profile
        self.mode = mode
        self.vad = VoiceActivity(minimum_db)
        self.wake = None
        self.wake_name = wake_name
        self.manual = not wake_name and wake_factory is None
        with ExitStack() as stack:
            self.asr = None
            if mode != "noise":
                self.asr = recognizer()
                stack.callback(self.asr.close)
            if wake_factory and mode in ("dialogue", "listen"):
                self.wake = WakePrefix(wake_factory())
                stack.callback(self.wake.close)
            self.echo = Echo() if native else None
            if self.echo:
                stack.callback(self.echo.close)
            self._resources = stack.pop_all()
        self.left = np.empty(0, np.float32)
        self.done = False
        self.processing = False
        self._reset()

    def _reset(self):
        self.history = deque(maxlen=10)
        self.frames = []
        self.pending = []
        self.quiet = self.loud = self.voiced = 0
        self.preview = None
        self.text = ""

    def close(self):
        self._resources.close()

    def feed(self, pcm, follow_up: bool = False):
        ref = None
        if self.echo:
            samples, ref = self.echo.apply(pcm)
        else:
            samples = np.frombuffer(pcm, "<i2").astype(np.float32) / 32768
        data = np.concatenate((self.left, samples))
        end = len(data) - len(data) % FRAME
        self.left = data[end:].copy()
        events = []
        for x in data[:end].reshape(-1, FRAME):
            if self.done or self.stopped.is_set():
                break
            active = self.vad(x)
            # Raise the floor for residual dialogue when a render signal is present.
            if self.echo and ref > -65:
                floor = min(0.009, max(0.003, 10 ** ((ref - 17) / 20)))
                active = active and np.mean(x*x) >= (floor if self.frames else 1.3 * floor)**2
            if not self.frames:
                self.history.append(x)
                self.loud = self.loud + 1 if active else 0
                if self.loud < 3:
                    continue
                self.frames = list(self.history)
                self.voiced = self.loud
                if self.mode == "enroll":
                    self.asr.start()
                    self.pending = self.frames.copy()
            else:
                self.frames.append(x)
                if self.mode == "enroll":
                    self.pending.append(x)
                self.quiet = 0 if active else self.quiet + 1
                self.voiced += int(active)
            if len(self.pending) >= 6:
                self.text = self.asr.push(np.concatenate(self.pending))
                self.pending.clear()
            if self.mode in ("listen", "noise") and len(self.frames) >= 36 and len(self.frames) % 16 == 4:
                self.preview = self.profile.preview(np.concatenate(self.frames[-63:]))
            if self.quiet >= (30 if self.mode == "enroll" else 21) or len(self.frames) >= 405:
                if self.voiced >= (7 if self.mode == "dialogue" else 10):
                    self.processing = True
                    try:
                        result = self.finish(follow_up=follow_up)
                    finally:
                        self.processing = False
                    if self.mode != "dialogue" or result["matched"] is not False:
                        events.append(result)
                else:
                    self._reset()
        if not self.done:
            events.append(dict(type="meter", db=level_db(samples), ref=ref, speech=bool(self.frames),
                               seconds=round(len(self.frames) * FRAME / RATE, 1),
                               score=self.preview, text=self.text if self.mode == "enroll" else ""))
        return events

    def _recognize(self, audio, *, follow_up):
        if self.stopped.is_set():
            return ""
        if self.profile is None:
            self.asr.start()
        elif follow_up:
            self.asr.start_follow_up()
        elif self.mode == "dialogue":
            self.asr.start_verified()
        else:
            self.asr.start()
        step = 6 * FRAME
        for offset in range(0, len(audio), step):
            if self.stopped.is_set():
                return ""
            self.asr.push(audio[offset:offset + step])
        return "" if self.stopped.is_set() else self.asr.finish()

    def finish(self, *, follow_up: bool = False):
        if not self.frames:
            raise ValueError("Речи не слышно. Проверьте микрофон и повторите.")
        end = len(self.frames) - max(0, self.quiet - 5)
        audio = np.concatenate(self.frames[:end])
        duration = round(len(audio) / RATE, 2)
        pending = self.pending
        self._reset()
        if self.mode == "enroll":
            self.done = True
            if pending:
                self.asr.push(np.concatenate(pending))
            if self.stopped.is_set():
                raise ValueError("Время записи закончилось.")
            text = self.asr.finish()
            if self.stopped.is_set():
                raise ValueError("Время записи закончилось.")
            number = self.profile.status()["count"]
            if number >= len(PHRASES):
                raise ValueError("Профиль заполнен.")
            if not prompt_matches(PHRASES[number], text):
                raise ValueError("Не удалось разобрать фразу с экрана. Повторите её целиком в тишине.")
            return dict(type="enrolled", profile=self.profile.enroll(audio))
        continuing = self.mode == "dialogue" and not self.manual and follow_up
        if self.profile is None:
            result = dict(matched=None, score=None)
        elif continuing:
            result = self.profile.verify_follow_up(audio)
        elif self.wake:
            result = self.profile.verify_wake(audio)
        else:
            result = self.profile.verify(audio)

        # Verify the speaker before either remote call. A configured detector
        # must accept the prefix before a full recording may reach STT.
        accepted = self.mode != "noise" and (self.profile is None or result["matched"] is True)
        if accepted and self.wake and not continuing and not self.stopped.is_set():
            self.wake.start(audio)
            accepted = not self.stopped.is_set() and self.wake.finish()
        text = ""
        if accepted and not self.stopped.is_set():
            if result.get("name_only"):
                text = self.wake_name or ""
            else:
                text = self._recognize(audio, follow_up=continuing)
        addressed = bool(self.wake_name and is_call(text, self.wake_name))
        wake = bool(words(text) and (addressed or self.wake and not continuing and accepted))
        if (self.manual and self.mode == "dialogue") or (self.mode == "listen" and (wake or self.manual)):
            self.done = True
        return dict(type="result", text=text, wake=wake, seconds=duration, manual=self.manual,
                    follow_up=continuing and not wake and bool(words(text)), **result)
