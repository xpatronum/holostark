"""In-process GigaAM v4 RNN-T on CPU using the audio.cpp streaming C ABI."""

import ctypes as ct

from src.holostark.launcher.platform import ROOT
from .audio_cpp import AudioStream, LIBRARY as LIBRARY
from .mask import IRecognitionProvider, Samples

WEIGHTS = ROOT / ".models/speaker-probe/gigaam-v4-rnnt-q8_0.gguf"
_NOT_AVAILABLE = 7  # No new partial transcript in this event.


class GigaAM(AudioStream, IRecognitionProvider):
    """One reusable session. Serialize calls and close when the client disconnects."""

    def __init__(self):
        super().__init__(WEIGHTS, b"asr", 5, {b"gigaam_asr.future_context_ms": b"320"})

    def _text(self, result):
        text = ct.c_char_p()
        status = self._lib.result_text(result, ct.byref(text), None)
        if status == _NOT_AVAILABLE:
            return ""
        self._check(status)
        return (text.value or b"").decode("utf-8")

    def start(self):
        self._start()
        self._partial = ""

    def push(self, samples: Samples) -> str:
        event = self._push(samples)
        if event:
            try:
                # The event contains a delta. Spaces across chunks are meaningful.
                self._partial += self._text(self._lib.event_as_result(event))
            finally:
                self._lib.event_free(event)
        return self._partial

    def finish(self) -> str:
        """Flush the encoder and return the authoritative cumulative text."""
        result = self._finish()
        try:
            return self._text(result).strip()
        finally:
            self._lib.result_free(result)
