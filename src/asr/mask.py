"""Contracts for microphone recognition and speaker verification."""

import abc
from dataclasses import dataclass
from typing import NotRequired, TypedDict

import numpy as np
from numpy.typing import NDArray

Samples = NDArray[np.float32]


@dataclass(frozen=True)
class Detection:
    """One acoustic match, with an end sample relative to the start of the stream."""

    sample: int
    probability: float


class IWakeDetector(abc.ABC):
    """Local keyword spotting on mono float32 at 16 kHz. A hit never authenticates a speaker."""

    prefix_samples = 28000  # 1.75 s at 16 kHz, including VAD preroll.

    @abc.abstractmethod
    def reset(self) -> None:
        """Start a new utterance, discarding any unfinished one."""

    @abc.abstractmethod
    def push(self, samples: Samples) -> list[Detection]:
        """Return new hits in chronological order."""

    @abc.abstractmethod
    def finish(self) -> list[Detection]:
        """Flush the tail without repeating hits already emitted by push."""

    @abc.abstractmethod
    def close(self) -> None:
        """Release the stream."""


@dataclass(frozen=True)
class WakeMatch:
    score: float
    threshold: float
    offset: int = 0  # Samples to skip before decoding a late address.

    @property
    def detected(self) -> bool:
        return self.score >= self.threshold


class IWakeLocator(IWakeDetector):
    """Optional localization for detectors that can separate an opening from playback."""

    threshold: float
    match: WakeMatch
    echo_cancelled: bool = False

    @abc.abstractmethod
    def locate(self, audio: Samples, *, echo_cancelled: bool = False) -> WakeMatch:
        """Return the raw score, the effective cutoff and the audio start to decode."""


class IRecognitionProvider(abc.ABC):
    """Single synchronous stream. All calls run on the microphone worker."""

    handles_wake_word = False

    @abc.abstractmethod
    def start(self) -> None:
        """Reset for a new utterance, discarding any unfinished stream."""

    def start_verified(self) -> None:
        """Begin a verified initial request, still requiring the wake name."""
        self.start()

    def start_follow_up(self) -> None:
        """Begin an owner-verified continuation without requiring another wake."""
        self.start()

    @abc.abstractmethod
    def push(self, samples: Samples) -> str:
        """Accept mono float32 at 16 kHz and return the cumulative transcript."""

    @abc.abstractmethod
    def finish(self) -> str:
        """Flush the recognizer and return the full final transcript."""

    @abc.abstractmethod
    def close(self) -> None:
        """Release the session."""


class ProfileStatus(TypedDict):
    count: int
    required: int
    ready: bool
    limit: int
    consistency: float | None
    threshold: float
    auto_threshold: float
    manual: bool


class Verification(TypedDict):
    score: float | None
    threshold: float
    matched: bool
    reason: str
    name_only: NotRequired[bool]


class ISpeakerProfile(abc.ABC):
    """One local speaker. All audio inputs are mono float32 at 16 kHz."""

    @abc.abstractmethod
    def status(self) -> ProfileStatus:
        """Return enrollment progress and settings without private features."""

    @abc.abstractmethod
    def enroll(self, audio: Samples) -> ProfileStatus:
        """Validate one utterance and update the enrolled voice."""

    @abc.abstractmethod
    def preview(self, audio: Samples) -> float | None:
        """Return a provisional score for the UI, or None for insufficient audio."""

    @abc.abstractmethod
    def verify(self, audio: Samples) -> Verification:
        """Decide whether the whole utterance matches the enrolled voice."""

    def verify_follow_up(self, audio: Samples) -> Verification:
        """Verify every continuation, even when no wake word is required."""
        return self.verify(audio)

    def verify_wake(self, audio: Samples) -> Verification:
        """Verify a possibly short keyword utterance without skipping identity checks."""
        return self.verify(audio)

    @abc.abstractmethod
    def set_threshold(self, value: float | None) -> ProfileStatus:
        """Set a manual threshold or restore automatic calibration with None."""

    @abc.abstractmethod
    def reset(self) -> ProfileStatus:
        """Delete enrollment and calibration state."""
