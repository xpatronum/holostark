"""Stream local WAV files through the same recognizer as the microphone."""

import wave
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import numpy as np

from holostark.stt import IRecognitionProvider

from .audio_cpp import RATE
from .live_gigaam import LIBRARY, WEIGHTS, GigaAM


def _recognizer() -> IRecognitionProvider:
    if not LIBRARY.is_file() or not WEIGHTS.is_file():
        raise RuntimeError("Run 'holostark setup stt' to prepare audio.cpp and the GigaAM model.")
    return GigaAM()


def transcribe(path: Path, factory: Callable[[], IRecognitionProvider] = _recognizer) -> str:
    """Stream mono or stereo PCM in bounded blocks, flushing the resampler once."""
    try:
        with wave.open(str(path), "rb") as source:
            return _read(source, factory)
    except (wave.Error, EOFError) as exc:
        raise ValueError("Expected a 16-bit PCM WAV file.") from exc


def _read(source: wave.Wave_read, factory: Callable[[], IRecognitionProvider]) -> str:
    channels, width, rate, remaining, *_ = source.getparams()
    if width != 2 or channels not in (1, 2) or not remaining:
        raise ValueError("Expected a non-empty mono or stereo 16-bit PCM WAV file.")
    converter = None
    if rate != RATE:
        try:
            import soxr
        except ImportError as exc:
            raise RuntimeError("Install 'holostark[stt]' to resample audio.") from exc
        converter = soxr.ResampleStream(rate, RATE, 1)
    block_size = min(65536, max(1, rate // 4))
    with closing(factory()) as recognizer:
        recognizer.start()
        while remaining:
            count = min(remaining, block_size)
            data = source.readframes(count)
            if len(data) != count * channels * width:
                raise ValueError("Truncated WAV data.")
            remaining -= count
            samples = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768
            if channels == 2:
                samples = samples.reshape(-1, 2).mean(axis=1)
            if converter is not None:
                samples = converter.resample_chunk(samples, last=remaining == 0)
            if samples.size:
                recognizer.push(samples)
        return recognizer.finish()
