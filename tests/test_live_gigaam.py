"""Partial transcript semantics, native session reuse and stream cancellation."""

import ctypes as ct
from pathlib import Path
import wave

import numpy as np
import pytest

from src.asr import live_gigaam


class FakeLibrary:
    """Return two deltas with an empty event between them, then a final correction."""

    def __init__(self):
        self.offsets = []
        self.released = []

    def stream_push(self, session, ptr, frames, rate, channels, start, event):
        assert rate == 16000 and channels == 1
        self.offsets.append(start)
        ct.cast(event, ct.POINTER(ct.c_void_p))[0] = len(self.offsets)
        return 0

    def event_as_result(self, value):
        return value

    def event_free(self, value):
        self.released.append(value.value)

    def stream_finish(self, session, result):
        ct.cast(result, ct.POINTER(ct.c_void_p))[0] = 4
        return 0

    def result_text(self, result, text, language):
        if result.value == 2:
            return 7
        part = {1: b"one", 3: b" two", 4: b"One two."}[result.value]
        ct.cast(text, ct.POINTER(ct.c_char_p))[0] = part
        return 0

    def result_free(self, value):
        self.released.append(value.value)


def test_deltas_and_final_result():
    engine = object.__new__(live_gigaam.GigaAM)
    engine._lib = FakeLibrary()
    engine._session = None
    engine._offset = 0
    engine._partial = ""
    engine._active = True
    with pytest.raises(ValueError):
        engine.push(np.zeros((10, 2)))
    with pytest.raises(ValueError):
        engine.push(np.array([np.nan]))
    assert engine.push(np.zeros(3)) == "one"
    assert engine.push(np.zeros(0)) == "one"
    assert engine.push(np.zeros(10)[::2]) == "one"
    assert engine.push(np.ones(1)) == "one two"
    assert engine.finish() == "One two."
    assert engine._lib.offsets == [0, 3, 8]
    assert engine._lib.released == [1, 2, 3, 4]
    with pytest.raises(RuntimeError):
        engine.finish()


AUDIO = Path("outputs/speaker_probe/audio/7-aec.wav")


@pytest.mark.skipif(not all(p.exists() for p in (AUDIO, live_gigaam.WEIGHTS, live_gigaam.LIBRARY)),
                    reason="Needs local GigaAM, audio.cpp and speaker probe")
def test_live_chunks_reset_and_close():
    with wave.open(str(AUDIO), "rb") as wav:
        pcm = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").astype(np.float32) / 32768
    engine = live_gigaam.GigaAM()
    try:
        engine.start()
        engine.push(pcm[:30000])
        for length in (640, 3217):
            engine.start()
            partials = [engine.push(pcm[i:i + length]) for i in range(0, len(pcm), length)]
            final = engine.finish()
            assert final.casefold().startswith("к сожалению")
            assert any(t.strip() and final.startswith(t) for t in partials)
            assert all(y.startswith(x) for x, y in zip(partials, partials[1:]))
        engine.start()
        assert engine.finish() == ""
    finally:
        engine.close()
    engine.close()
    with pytest.raises(RuntimeError):
        engine.start()
