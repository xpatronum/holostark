"""Streaming keyword providers with bounded utterance prefixes."""

import ctypes as ct
from pathlib import Path

from .audio_cpp import AudioStream, RATE
from .mask import Detection, IWakeDetector, IWakeLocator, Samples
from .micro import MicroWakeDetector

__all__ = ["AudioCppWakeDetector", "MicroWakeDetector", "WakePrefix"]


class AudioCppWakeDetector(AudioStream, IWakeDetector):
    """Run one open_wake_word GGUF in a reusable CPU session."""

    def __init__(self, model: Path, threshold: float = 0.94):
        if not 0 < threshold < 1:
            raise ValueError("Wake threshold must be between 0 and 1")
        super().__init__(model, b"wake", 1)
        self.threshold = threshold

    def reset(self) -> None:
        lib = self._lib
        request = lib.request_create()
        if not request:
            raise MemoryError("Could not allocate audio.cpp request")
        try:
            self._check(lib.request_set_audio(request, None, 0, RATE, 1))
            self._check(lib.request_set_option(request, b"threshold", str(self.threshold).encode()))
            self._start(request)
            self._seen = 0
        finally:
            lib.request_free(request)

    def push(self, samples: Samples) -> list[Detection]:
        event = self._push(samples)
        if not event:
            return []
        hits = []
        try:
            for i in range(self._lib.event_voice_activity_count(event)):
                kind, sample, score = ct.c_int(), ct.c_int64(), ct.c_float()
                self._check(self._lib.event_voice_activity(
                    event, i, ct.byref(kind), ct.byref(sample), ct.byref(score)))
                if kind.value == 2:  # AUDIOCPP_VOICE_ACTIVITY_SPEECH_SEGMENT
                    hits.append(Detection(sample.value, score.value))
        finally:
            self._lib.event_free(event)
        self._seen += len(hits)
        return hits

    def finish(self) -> list[Detection]:
        result = self._finish()
        hits = []
        try:
            # The final native result also includes previously emitted segments.
            for i in range(self._seen, self._lib.result_segment_count(result)):
                end, score = ct.c_int64(), ct.c_float()
                self._check(self._lib.result_segment(result, i, None, ct.byref(end), ct.byref(score), None))
                hits.append(Detection(end.value, score.value))
            return hits
        finally:
            self._lib.result_free(result)


class WakePrefix:
    """Score only the beginning of a VAD utterance, including its buffered onset."""

    def __init__(self, detector: IWakeDetector, *, echo_cancelled: bool = False):
        self.detector = detector
        if isinstance(detector, IWakeLocator):
            detector.echo_cancelled = echo_cancelled

    def start(self, onset: Samples) -> None:
        self.detector.reset()
        self.remaining = getattr(self.detector, "prefix_samples", IWakeDetector.prefix_samples)
        self.detected = False
        self.push(onset)

    def push(self, samples: Samples) -> None:
        if self.remaining:
            block = samples[:self.remaining]
            self.remaining -= len(block)
            self.detected = bool(self.detector.push(block))
            if self.detected or not self.remaining:
                self._flush()

    def _flush(self) -> None:
        tail = self.detector.finish()
        self.detected = self.detected or bool(tail)
        self.remaining = 0

    def finish(self) -> bool:
        if self.remaining:
            self._flush()
        return self.detected

    def close(self) -> None:
        self.detector.close()
