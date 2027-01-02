"""Bound the speech sent to an optional, explicitly configured wake detector."""

from .mask import IWakeDetector, Samples

RATE = 16000


class WakePrefix:
    """Score only the beginning of a VAD utterance, including its buffered onset."""

    def __init__(self, detector: IWakeDetector):
        self.detector = detector

    def start(self, onset: Samples) -> None:
        self.detector.reset()
        self.remaining = RATE * 1750 // 1000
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
