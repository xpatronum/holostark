"""One local WeSpeaker profile. Input is mono float32 at 16 kHz after AEC/VAD."""

import json
import math
import os
from pathlib import Path
import tempfile
from threading import RLock

import numpy as np

from src.holostark.launcher.platform import ROOT
from .mask import ISpeakerProfile, ProfileStatus, Samples, Verification
from .policy import VoicePolicy
from .speaker import ENCODER_SHA256, SpeakerEncoder

MODEL = ROOT / ".models/Wespeaker--resnet34/model.onnx"
RATE = 16000
REQUIRED = 3
MAX_SAMPLES = 8


def _speech(audio, minimum):
    """Trim long quiet borders. Reject near silence, overload and steady noise."""
    x = np.asarray(audio, dtype=np.float32)
    if x.ndim != 1 or len(x) > RATE * 30 or not np.isfinite(x).all():
        raise ValueError("Нужна корректная монофоническая запись до 30 секунд.")
    if len(x) < minimum * RATE:
        raise ValueError(f"Слишком коротко. Говорите хотя бы {minimum:g} с.")
    if np.max(np.abs(x)) > 1.01:
        raise ValueError("Уровень выше допустимого диапазона микрофона.")
    # 20 ms RMS, removing DC for the level check only.
    frames = x[:len(x) // 320 * 320].reshape(-1, 320)
    level = np.std(frames, axis=1)
    loud = np.percentile(level, 95)
    if loud < 0.006:
        raise ValueError("Слишком тихо. Подойдите к микрофону.")
    active = np.flatnonzero(level > max(0.0022, loud * 0.05))
    if (active[-1] - active[0] + 1) * 0.02 < minimum or len(active) * 0.02 < minimum * 0.6:
        raise ValueError("Мало речи. Произнесите более длинную фразу.")
    x = x[max(0, active[0] - 2) * 320:(active[-1] + 3) * 320]
    if np.mean(np.abs(x) >= 0.995) > 0.005:
        raise ValueError("Микрофон перегружен. Уменьшите усиление.")
    if np.percentile(level[active], 10) > loud * 0.64:
        raise ValueError("Ровный шум вместо речи. Уберите источник шума.")
    return x


def _threshold(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not 0.2 <= value <= 0.9:
        raise ValueError("Порог должен быть числом от 0,20 до 0,90.")
    return float(value)


class VoiceProfile(ISpeakerProfile):
    def __init__(self, path: Path, *, policy: VoicePolicy | None = None):
        self._policy = policy
        self.path = Path(path)
        self._lock = RLock()
        self._vectors = np.empty((0, 256), dtype=np.float32)
        self._manual = None
        if self.path.exists():
            try:
                state = json.loads(self.path.read_text(encoding="utf-8"))
                vectors = np.array(state["vectors"], dtype=np.float32)
                if vectors.shape == (0,):
                    vectors = vectors.reshape(0, 256)
                if (state["encoder"] != ENCODER_SHA256 or vectors.ndim != 2 or vectors.shape[1] != 256
                        or len(vectors) > MAX_SAMPLES
                        or not np.allclose(np.linalg.norm(vectors, axis=1), 1, atol=1e-4)
                        or (len(vectors) and np.min(vectors @ vectors.T) < 0.1799)):
                    raise ValueError
                self._vectors = vectors
                self._manual = _threshold(state["threshold"])
            except (TypeError, KeyError, ValueError, OverflowError) as exc:
                raise ValueError("Повреждён профиль голоса или изменилась модель.") from exc
        self._encoder = SpeakerEncoder(MODEL)

    def _save(self, vectors, manual):
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fp:
                json.dump({"encoder": ENCODER_SHA256, "vectors": vectors.tolist(),
                           "threshold": manual}, fp, allow_nan=False)
            os.replace(tmp, self.path)
        finally:
            Path(tmp).unlink(missing_ok=True)
        self._vectors, self._manual = vectors, manual
        return self.status()

    def status(self) -> ProfileStatus:
        with self._lock:
            n = len(self._vectors)
            consistency = None
            if n > 1:
                pairs = (self._vectors @ self._vectors.T)[np.triu_indices(n, k=1)]
                consistency = float(np.median(pairs))
            # Heuristic starting point only. Calibrate with held-out speech in the room.
            auto = round(min(0.52, max(0.35, 0.70 * consistency)), 3) if n >= REQUIRED else 0.4
            if self._policy is not None:
                auto = self._policy.long_threshold
            return dict(count=n, required=REQUIRED, ready=n >= REQUIRED, limit=MAX_SAMPLES,
                        consistency=consistency, threshold=self._manual or auto,
                        auto_threshold=auto, manual=self._manual is not None)

    def set_threshold(self, value: float | None) -> ProfileStatus:
        with self._lock:
            return self._save(self._vectors, _threshold(value))

    def reset(self) -> ProfileStatus:
        with self._lock:
            self.path.unlink(missing_ok=True)
            self._vectors = self._vectors[:0].copy()
            self._manual = None
            return self.status()

    def _center(self):
        center = self._vectors.mean(axis=0)
        return center / np.linalg.norm(center)

    def _windows(self, x):
        # Check both ends, plus interior windows for longer commands.
        size = int(RATE * 1.5)
        if len(x) < 2 * RATE:
            return
        starts = np.linspace(0, len(x) - size, math.ceil((len(x) - size) / size) + 1, dtype=int)
        for start in starts:
            window = x[start:start + size]
            if np.std(window) >= 0.003:
                yield self._encoder(window)

    def enroll(self, audio: Samples) -> ProfileStatus:
        with self._lock:
            if len(self._vectors) >= MAX_SAMPLES:
                raise ValueError("Профиль заполнен. Для новой записи сбросьте профиль.")
            x = _speech(audio, 2)
            if len(x) > RATE * 10:
                raise ValueError("Запишите фразу длиной от 2 до 10 секунд.")
            vector = self._encoder(x)
            if len(self._vectors):
                scores = self._vectors @ vector
                if max(scores) >= 0.995:
                    raise ValueError("Этот образец уже есть. Произнесите другую фразу.")
                if self._center() @ vector < 0.35 or min(scores) < 0.18:
                    raise ValueError("Голос отличается от предыдущих записей. Повторите в тишине.")
            windows = list(self._windows(x))
            if not windows:
                raise ValueError("Недостаточно громкой речи. Подойдите к микрофону.")
            if np.min(np.inner(windows, windows)) < 0.12:
                raise ValueError("Голос меняется внутри фразы. Повторите без фоновой речи.")
            return self._save(np.vstack([self._vectors, vector]), self._manual)

    def preview(self, audio: Samples) -> float | None:
        with self._lock:
            if len(self._vectors) < REQUIRED:
                return None
            try:
                x = _speech(audio[-2 * RATE:], 0.65)
            except ValueError:
                return None
            return float(self._center() @ self._encoder(x))

    def verify(self, audio: Samples) -> Verification:
        return self._verify(audio, follow_up=False)

    def verify_follow_up(self, audio: Samples) -> Verification:
        return self._verify(audio, follow_up=True)

    def verify_wake(self, audio: Samples) -> Verification:
        return self._verify(audio, follow_up=False, keyword=True)

    def _verify(self, audio: Samples, *, follow_up: bool, keyword: bool = False) -> Verification:
        with self._lock:
            info = self.status()
            threshold = info["threshold"]

            def result(reason, score=None, matched=False):
                return dict(score=score, threshold=threshold, matched=matched, reason=reason)

            if not info["ready"]:
                return result("Сначала запишите три образца голоса.")
            try:
                minimum = 0.32 if keyword else 0.85
                x = _speech(audio, self._policy.minimum_seconds if self._policy else minimum)
            except ValueError as exc:
                return result(str(exc))
            adaptive = self._policy is not None and not info["manual"]
            if adaptive:
                threshold = self._policy.threshold(len(x) / RATE, follow_up=follow_up)
            elif keyword and len(x) < RATE and not info["manual"]:
                threshold = min(threshold, 0.40)
            center = self._center()
            score = float(center @ self._encoder(x))
            if score < threshold:
                return result("Сходство с профилем ниже порога.", score)
            # A long, strongly matched prefix must not mask a different speaker
            # taking over the command. Short windows have lower scores than full clips.
            window_floor = (max(0.15, threshold * 0.5, score * 0.35) if adaptive and follow_up
                            else max(0.15, threshold * 0.55, score * 0.45))
            for window in self._windows(x):
                if center @ window < window_floor:
                    return result("Часть фразы не совпала с профилем. Повторите без помех.", score)
            match = result("Голос совпал с профилем.", score, True)
            if keyword and not adaptive and score < info["threshold"]:
                match["name_only"] = True
            return match
