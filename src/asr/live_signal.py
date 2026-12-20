"""Frame-level AEC, speech boundaries and speaker-gated recognition at 16 kHz."""

from collections import deque
from collections.abc import Callable
from contextlib import ExitStack, closing
import ctypes as ct
from difflib import SequenceMatcher
import re

import numpy as np

from src.holostark.launcher.capture import speex_library
from src.holostark.launcher.platform import ROOT

from .live_gigaam import GigaAM
from .mask import IRecognitionProvider, ISpeakerProfile, IWakeDetector, IWakeLocator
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


# Match only a complete opening name. ASR can split the syllables or
# confuse unstressed vowels and the final consonant. Both "Джарус" and
# "Дарвин" are two edits from "Джарвис", so constrain the reduced forms.
_WAKE_NAME = re.compile(
    r"^[\W_]*(?P<name>"
    r"дж[аеёоэ]р[\s\u2010\u2011-]*в[еиыэ][сз]ь?"
    r"|дж[ао]рв?у[сз]"
    r"|ж[ао]рв[ие]с|дж[ао]вис|джаравис"
    r"|дж[ае]рвиш?|джарлис|д?жарес"
    r"|j[aeo]rv[ie]s|javis"
    r")(?!\w)",
    re.IGNORECASE,
)


def canonical_call(text: str) -> str | None:
    """Return a voice command with a consistent name, preserving the request verbatim."""
    match = _WAKE_NAME.match(text)
    if not match:
        return None
    return text[:match.start("name")] + "Джарвис" + text[match.end():]


def is_call(text: str) -> bool:
    return _WAKE_NAME.match(text) is not None


def interruption_kind(command: list[str]) -> str | None:
    """Classify a complete control phrase after stripping the opening name."""
    phrase = " ".join(command).removeprefix("пожалуйста ").removesuffix(" пожалуйста")
    if phrase in {"стоп", "замолчи", "отмена", "stop"}:
        return "stop"
    if (phrase in {"остановись", "останови", "подожди", "погоди", "хватит", "пауза", "стой",
                   "прервись", "не продолжай", "помолчи", "прекрати", "хватит говорить",
                   "так стоп", "все стоп", "стоп джарвис"}
            or command and all(word in ("стоп", "stop") for word in command)):
        return "pause"
    return None


def is_interruption(text: str) -> bool:
    call = canonical_call(text)
    command = words(call)[1:] if call else words(text)
    return bool(call and not command) or interruption_kind(command) is not None


# Only an acoustic hit can disambiguate a mistranscribed name such as "Java".
# Preserve the rest of the command, including punctuation used by stop handling.
_ACOUSTIC_ADDRESS = re.compile(
    r"^\W*(?:(?:эй|привет|слушай|окей|алло|hey)\W+)?"
    r"(?:дж[ае]р?[ -]?в[ие][сзш]?|дж[ае](?:р|рал|л)[аиеы][сз]|жарвис|jarvis|javis|java|д?жава)\b", re.IGNORECASE)


def _acoustic_call(text: str) -> str | None:
    """Keep the request when ASR dropped the name or decoded it as another word."""
    # GigaAM can emit a short extra word before the name.
    # This repair is only valid with an independent acoustic trigger.
    leading = re.match(r"^[^\w]*(?:в|и|in)\s+", text, re.IGNORECASE)
    if leading and (call := canonical_call(text[leading.end():])):
        return call
    # A name mentioned later in a sentence is not an opening command.
    tokens = words(text)
    if not tokens or any(is_call(" ".join(tokens[i:i + 2])) for i in range(1, len(tokens))):
        return None
    # Strip only a likely misrecognition of the opening name. In particular,
    # preserve the first verb if ASR returned just the command (e.g. "стоп").
    prefix = re.match(
        r"^[^\w]*(?:дж[ао]рр?[еи]|д?ж[ао]вись|жалвиз|драйвис|жавесть|жарли|джасти|сервис|jar?vis?|jaras|javais)(?!\w)",
        text, re.IGNORECASE,
    )
    if prefix:
        return "Джарвис" + text[prefix.end():]
    return "Джарвис, " + text.strip()


def _foreground(audio: np.ndarray) -> np.ndarray | None:
    """Find a nearby speaker starting over quieter playback in the VAD preamble."""
    # Estimate foreground level from the opening 2.2 s in 40 ms frames.
    frame = RATE // 25
    count = len(audio) // frame
    if count < 16:
        return None
    rms = np.sqrt(np.mean(np.square(audio[:count * frame].reshape(count, frame)), axis=1))
    peak = np.percentile(rms[:55], 96)
    if peak < 0.008:
        return None
    loud = np.flatnonzero(rms[:42] > 0.52 * peak)
    if not len(loud):
        return None
    onset = int(loud[0])
    if onset < 11 or np.mean(rms[:onset - 2]) > 0.32 * peak:
        return None
    # A quiet tail can also belong to playback. Keep every loud frame and
    # 200 ms of context on both sides, including soft initial/final consonants.
    last = int(np.flatnonzero(rms > 0.32 * peak)[-1])
    end = (last + 6) * frame if count - last >= 14 else len(audio)
    return audio[(onset - 5) * frame:end]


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


def _isolate_command(stereo, length):
    """Retry a short overlap with a separately adapted echo canceller."""
    ref = np.frombuffer(stereo, "<i2")[1::2]
    if not len(ref) or level_db(ref / 32768.) < -65:
        return None
    with closing(Echo()) as retry:
        # Learn the current playback delay before processing the onset.
        # Never rewind the live canceller or change the main transcript.
        retry.apply(stereo)
        clean, _ = retry.apply(stereo)
    frame = RATE // 50
    count = min(len(clean), length + RATE // 2) // frame
    if not count:
        return None
    clean = clean[-count * frame:]
    rms = np.sqrt(np.mean(clean.reshape(-1, frame) ** 2, axis=1))
    loud = np.flatnonzero(rms > max(.004, .1 * rms.max()))
    if not len(loud):
        return None
    # Keep 200 ms at either side of the residual speech for soft consonants.
    return clean[max(0, loud[0] - 10) * frame:(loud[-1] + 11) * frame]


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

    def __init__(self, profile: ISpeakerProfile | None, mode: str, native: bool,
                 recognizer: Callable[[], IRecognitionProvider] = GigaAM, *,
                 wake_factory: Callable[[], IWakeDetector] | None = None):
        if profile is None and mode not in ("dialogue", "listen"):
            raise ValueError("Проверка голоса отключена.")
        self.profile = profile
        self.mode = mode
        self.vad = VoiceActivity()
        self.wake = None
        with ExitStack() as stack:
            self.asr = recognizer()
            stack.callback(self.asr.close)
            if (wake_factory and mode in ("dialogue", "listen")
                    and not getattr(type(self.asr), "handles_wake_word", False)):
                self.wake = WakePrefix(wake_factory(), echo_cancelled=native)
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
        self._follow_up = None
        self._interrupt_id = None
        self._echo_turn = None
        self._echo_tail = b""

    def close(self):
        self._resources.close()

    def feed(self, pcm, follow_up: str | bool = False, interrupt_id: str | None = None):
        ref = None
        if self.echo:
            samples, ref = self.echo.apply(pcm)
            if self._echo_turn != interrupt_id:
                self._echo_turn, self._echo_tail = interrupt_id, b""
            if interrupt_id and self.profile is None:
                # Only keep the last three seconds of this answer in memory.
                self._echo_tail = (self._echo_tail + pcm)[-3 * RATE * 4:]
        else:
            samples = np.frombuffer(pcm, "<i2").astype(np.float32) / 32768
        data = np.concatenate((self.left, samples))
        end = len(data) - len(data) % FRAME
        self.left = data[end:].copy()
        events = []
        wake_only = self.profile is None and self.wake is not None
        start, hold = (0.45, 0.36) if wake_only else (0.57, 0.36)
        if wake_only and self.echo:
            # AEC can attenuate the onset of a short or raspy call. The
            # render-dependent energy check below still rejects quiet leaks.
            start, hold = 0.38, 0.26
        for x in data[:end].reshape(-1, FRAME):
            if self.done:
                break
            probability = self.vad(x)
            active = probability >= (hold if self.frames else start)
            # Silero can detect very quiet dialogue left after AEC and join it to
            # a real command. Use hysteresis only when a render signal is present.
            if self.echo and ref > -65:
                floor = min(0.009, max(0.003, 10 ** ((ref - 17) / 20)))
                active = active and np.mean(x*x) >= (floor if self.frames else 1.3 * floor)**2
            # A rough voice can have high residual energy but a weak VAD
            # score. Admit it to the keyword detector above the maximum
            # playback floor. Never use energy alone to activate a request.
            if wake_only and self.echo and not active and probability >= (0.05 if self.frames else 0.15):
                active = np.mean(x*x) >= 0.012**2
            if not self.frames:
                self.history.append(x)
                self.loud = self.loud + 1 if active else 0
                if self.loud == 1 and self.mode == "dialogue":
                    # Admit speech by onset. A long request may finish after
                    # the deadline, but earlier playback must never qualify.
                    self._follow_up = follow_up
                    self._interrupt_id = interrupt_id
                if self.loud < 3:
                    continue
                self.frames = list(self.history)
                if self.wake:
                    self.wake.start(np.concatenate(self.frames))
                self.voiced = self.loud
                if self.profile is None or self.mode == "enroll":
                    self.asr.start()
                    self.pending = self.frames.copy()
            else:
                self.frames.append(x)
                if self.profile is None or self.mode == "enroll":
                    self.pending.append(x)
                self.quiet = 0 if active else self.quiet + 1
                if self.wake:
                    self.wake.push(x)
                self.voiced += int(active)
            if len(self.pending) >= 6:
                self.text = self.asr.push(np.concatenate(self.pending))
                self.pending.clear()
            if (self.profile is not None and self.mode in ("listen", "noise")
                    and len(self.frames) >= 36 and len(self.frames) % 16 == 4):
                self.preview = self.profile.preview(np.concatenate(self.frames[-63:]))
            # Only unprofiled speech has a partial transcript. The final
            # transcript must independently confirm the command.
            # A bare name can be the first part of a longer request.
            early_stop = (self._interrupt_id and self.quiet >= 8 and not is_call(self.text)
                          and is_interruption(self.text))
            if early_stop or self.quiet >= (30 if self.mode == "enroll" else 21) or len(self.frames) >= 405:
                minimum = 6 if wake_only else 7 if self.mode == "dialogue" else 10
                if self.voiced >= minimum or (self._interrupt_id and self.voiced >= 4):
                    result = self.finish(interrupt_only=self.voiced < minimum)
                    if result is not None and (self.profile is None or self.mode != "dialogue" or result["matched"]):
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

    def _transcribe_foreground(self, audio):
        # A fresh stream keeps discarded playback out of the request.
        self.asr.start()
        for start in range(0, len(audio), 6 * FRAME):
            self.asr.push(audio[start:start + 6 * FRAME])
        self.asr.push(np.zeros(16 * FRAME, dtype=np.float32))
        return self.asr.finish()

    def _interruption(self, audio, text, stereo):
        if is_interruption(text):
            return audio, text
        if stereo and not is_call(text) and words(text) != ["сток"]:
            isolated = _isolate_command(stereo, len(audio))
            if isolated is None:
                return None
            audio = isolated
            text = self._transcribe_foreground(audio)
            if is_interruption(text):
                return audio, text
        if words(text) == ["сток"] and len(audio) < 1.2 * RATE:
            # GigaAM sometimes confuses the final consonant. Require a
            # second decode at a different speed to explicitly say "стоп".
            faster = np.interp(np.arange(0, len(audio) - 1, 1.2), np.arange(len(audio)), audio)
            if words(self._transcribe_foreground(faster.astype(np.float32))) == ["стоп"]:
                return audio, "Стоп"
        return None

    def _retry_overlapping_call(self, audio, text, offset):
        # A film and a command can land in one VAD segment. Only reconsider
        # a non-opening name followed by speech. The second ASR pass must
        # independently hear the name at the start of the trimmed segment.
        middle = words(text)[1:-1]
        if not any(is_call(" ".join(middle[i:i + 2])) for i in range(len(middle))):
            return None
        # Drop the extra context kept for soft consonants on the first pass.
        candidate = audio[offset + 560 * RATE // 1000:]
        if len(candidate) < RATE // 2:
            return None
        decoded = self._transcribe_foreground(candidate)
        call = canonical_call(decoded)
        if call and len(words(call)) > 1:
            return candidate, decoded, call
        return None

    def _address(self, audio, text, locator):
        call = canonical_call(text)
        match = locator.match
        offset = match.offset
        fallback = None if call else _acoustic_call(text)
        if fallback:
            foreground = _foreground(audio)
            retry = locator.locate(foreground, echo_cancelled=self.echo is not None) if foreground is not None else None
            if retry is not None and retry.detected:
                match, audio = retry, foreground
            if match.detected and (match.offset or match is retry):
                audio = audio[match.offset:]
                offset = 0
                text = self._transcribe_foreground(audio)
                call = canonical_call(text)
                fallback = None if call else _acoustic_call(text)

        if match.detected and not call and not fallback:
            if not words(text) and match.score >= locator.threshold:
                # Shift the ASR chunk boundaries once for a short address.
                # Empty decodes must never generate a request on their own.
                text = self._transcribe_foreground(np.pad(audio[offset:], (RATE * 60 // 1000, 0)))
                call = canonical_call(text)
                fallback = None if call else _acoustic_call(text)
            else:
                recovered = self._retry_overlapping_call(audio, text, offset)
                if recovered:
                    audio, text, call = recovered

        details = dict(wake_score=match.score, wake_threshold=match.threshold)
        if call:
            details["wake_source"] = "both" if match.detected else "text"
        elif match.detected:
            details["wake_source"] = "audio"
            call = fallback
        return audio, text, call, details

    def finish(self, *, interrupt_only=False):
        if not self.frames:
            raise ValueError("Речи не слышно. Проверьте микрофон и повторите.")
        end = len(self.frames) - max(0, self.quiet - 5)
        audio = np.concatenate(self.frames[:end])
        duration = round(len(audio) / RATE, 2)
        follow_up = self._follow_up
        interrupt_id = self._interrupt_id
        stereo = self._echo_tail if interrupt_id == self._echo_turn else b""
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
        continuing = self.mode == "dialogue" and bool(follow_up)
        if self.profile is None:
            result = dict(matched=False, speaker_verification=False, score=None, threshold=None, reason="")
            if pending:
                self.asr.push(np.concatenate(pending))
            text = self.asr.finish()
        else:
            if continuing:
                result = self.profile.verify_follow_up(audio)
            elif detected:
                result = self.profile.verify_wake(audio)
            else:
                result = self.profile.verify(audio)
            accepted = result["matched"] and self.mode in ("listen", "dialogue")
            text = self._recognize(audio, follow_up=continuing) if accepted else ""

        details = {}
        call = canonical_call(text)
        if detected and not continuing and not call and text:
            repaired, count = _ACOUSTIC_ADDRESS.subn("Джарвис", text, count=1)
            if count:
                call = repaired
        if result.get("name_only"):
            call = "Джарвис" if call else None
            text = call or ""

        # A speaker-gated decision must never be extended to a different
        # segment of audio. Only the explicit open mode may retry AEC or ASR.
        if interrupt_id:
            control = call or text
            if self.profile is None:
                stop = self._interruption(audio, control, stereo)
                control = stop[1] if stop else ""
            if is_interruption(control):
                details.update(_interrupt_id=interrupt_id, _interrupt_text=control)
                call = canonical_call(control)
            elif interrupt_only:
                return None

        if continuing and isinstance(follow_up, str):
            details["_follow_up"] = follow_up
        if (self.profile is None and self.wake and not continuing and not call
                and not details and isinstance(self.wake.detector, IWakeLocator)):
            _, _, call, details = self._address(audio, text, self.wake.detector)
        if self.profile is None and not continuing:
            text = ""
        if call and self.mode == "listen":
            self.done = True
        return dict(type="result", text=call or text, wake=bool(call), seconds=duration,
                    follow_up=continuing and not call and bool(words(text)), **result, **details)
