"""Frame-level AEC, speech boundaries and speaker-gated recognition at 16 kHz."""

from collections import deque
from collections.abc import Callable
from contextlib import ExitStack
import ctypes as ct
from difflib import SequenceMatcher
import re

import numpy as np

from src.holostark.launcher.capture import speex_library
from src.holostark.launcher.platform import ROOT

from .live_gigaam import GigaAM
from .mask import IRecognitionProvider, ISpeakerProfile, IWakeDetector
from .wakeword import WakePrefix

MODELS = ROOT / ".models/speaker-probe"
RATE = 16000
FRAME = 512
PHRASES = [
    "Сегодня я проверяю, как хорошо микрофон слышит мой голос.",
    "Открой окно и посмотри, какая сейчас погода за городом.",
    "Через несколько минут мы продолжим работу над нашим проектом.",
    "Завтра утром я собираюсь поехать в центр и встретиться с друзьями.",
    "Я хочу услышать музыку и немного отдохнуть после работы.",
    "Посмотри, сколько времени осталось до начала нашего совещания.",
    "Как только стемнеет, в доме зажгутся все лампы.",
    "Прочитай мне последние сообщения и напомни о планах на вечер.",
]


def words(text):
    return re.findall(r"[а-яa-z0-9]+", text.lower().replace("ё", "е"))


def is_call(text):
    tokens = words(text)
    return bool(tokens and tokens[0] in {"джарвис", "джервис", "джарвес", "jarvis"})


# Only an acoustic hit can disambiguate a mistranscribed name such as "Java".
# Preserve the rest of the command, including punctuation used by stop handling.
_ACOUSTIC_ADDRESS = re.compile(
    r"^\W*(?:(?:эй|привет|слушай|окей|алло|hey)\W+)?"
    r"(?:дж[ае]р?[ -]?в[ие][сзш]?|дж[ае](?:р|рал|л)[аиеы][сз]|жарвис|jarvis|javis|java|д?жава)\b", re.IGNORECASE)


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
    def __init__(self):
        import onnxruntime as rt
        options = rt.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        self.model = rt.InferenceSession(str(MODELS / "silero_vad_v6.onnx"), options,
                                         providers=["CPUExecutionProvider"])
        self.h = np.zeros((1, 1, 128), np.float32)
        self.c = np.zeros_like(self.h)
        self.context = np.zeros(64, np.float32)

    def __call__(self, x):
        window = np.concatenate((self.context, x))
        self.context = x[-64:]
        prob, self.h, self.c = self.model.run(None, {"input": window[None], "h": self.h, "c": self.c})
        return float(prob[0])


class Listener:
    """One bounded recording session. No transcript or microphone audio is written."""

    def __init__(self, profile: ISpeakerProfile, mode: str, native: bool,
                 recognizer: Callable[[], IRecognitionProvider] = GigaAM, *,
                 wake_factory: Callable[[], IWakeDetector] | None = None):
        self.profile = profile
        self.mode = mode
        self.vad = VoiceActivity()
        self.wake = None
        with ExitStack() as stack:
            self.asr = recognizer()
            stack.callback(self.asr.close)
            if (wake_factory and mode in ("dialogue", "listen")
                    and not getattr(type(self.asr), "handles_wake_word", False)):
                self.wake = WakePrefix(wake_factory())
                stack.callback(self.wake.close)
            self.echo = Echo() if native else None
            if self.echo:
                stack.callback(self.echo.close)
            self._resources = stack.pop_all()
        self.left = np.empty(0, np.float32)
        self.done = False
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
            if self.done:
                break
            probability = self.vad(x)
            active = probability >= (0.36 if self.frames else 0.57)
            # Silero can detect very quiet dialogue left after AEC and join it to
            # a real command. Use hysteresis only when a render signal is present.
            if self.echo and ref > -65:
                floor = min(0.009, max(0.003, 10 ** ((ref - 17) / 20)))
                active = active and np.mean(x*x) >= (floor if self.frames else 1.3 * floor)**2
            if not self.frames:
                self.history.append(x)
                self.loud = self.loud + 1 if active else 0
                if self.loud < 3:
                    continue
                self.frames = list(self.history)
                if self.wake:
                    self.wake.start(np.concatenate(self.frames))
                self.voiced = self.loud
                if self.mode == "enroll":
                    self.asr.start()
                    self.pending = self.frames.copy()
            else:
                self.frames.append(x)
                if self.mode == "enroll":
                    self.pending.append(x)
                self.quiet = 0 if active else self.quiet + 1
                if self.wake:
                    self.wake.push(x)
                self.voiced += int(active)
            if len(self.pending) >= 6:
                self.text = self.asr.push(np.concatenate(self.pending))
                self.pending.clear()
            if self.mode in ("listen", "noise") and len(self.frames) >= 36 and len(self.frames) % 16 == 4:
                self.preview = self.profile.preview(np.concatenate(self.frames[-63:]))
            if self.quiet >= (30 if self.mode == "enroll" else 21) or len(self.frames) >= 405:
                if self.voiced >= (7 if self.mode == "dialogue" else 10):
                    result = self.finish(follow_up=follow_up)
                    if self.mode != "dialogue" or result["matched"]:
                        events.append(result)
                else:
                    self._reset()
        if not self.done:
            events.append(dict(type="meter", db=level_db(samples), ref=ref, speech=bool(self.frames),
                               seconds=round(len(self.frames) * FRAME / RATE, 1),
                               score=self.preview, text=self.text if self.mode == "enroll" else ""))
        return events

    def _recognize(self, audio, *, follow_up):
        if follow_up:
            self.asr.start_follow_up()
        elif self.mode == "dialogue":
            self.asr.start_verified()
        else:
            self.asr.start()
        step = 6 * FRAME
        for offset in range(0, len(audio), step):
            self.asr.push(audio[offset:offset + step])
        return self.asr.finish()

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
            text = self.asr.finish()
            number = self.profile.status()["count"]
            if number >= len(PHRASES):
                raise ValueError("Профиль заполнен.")
            if not prompt_matches(PHRASES[number], text):
                raise ValueError("Не удалось разобрать фразу с экрана. Повторите её целиком в тишине.")
            return dict(type="enrolled", profile=self.profile.enroll(audio))
        detected = self.wake and self.wake.finish()
        continuing = self.mode == "dialogue" and follow_up
        if continuing:
            result = self.profile.verify_follow_up(audio)
        elif detected:
            result = self.profile.verify_wake(audio)
        else:
            result = self.profile.verify(audio)
        accepted = result["matched"] and self.mode in ("listen", "dialogue")
        text = self._recognize(audio, follow_up=continuing) if accepted else ""
        wake = accepted and is_call(text)
        if detected and accepted and not continuing and not wake:
            text, replacements = _ACOUSTIC_ADDRESS.subn("Джарвис", text, count=1)
            wake = bool(replacements)
        if result.get("name_only"):
            text = "Джарвис" if wake else ""
        if wake and self.mode == "listen":
            self.done = True
        return dict(type="result", text=text, wake=wake, seconds=duration,
                    follow_up=accepted and continuing and not wake and bool(words(text)), **result)
