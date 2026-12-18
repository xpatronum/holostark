"""In-process GigaAM v4 RNN-T on CPU using the audio.cpp streaming C ABI."""

import ctypes as ct
from contextlib import ExitStack
import os
import weakref

import numpy as np

from src.holostark.launcher.native import mic_library
from src.holostark.launcher.platform import ROOT, system_name
from .mask import IRecognitionProvider, Samples


LIBRARY = mic_library(system_name())
WEIGHTS = ROOT / ".models/speaker-probe/gigaam-v4-rnnt-q8_0.gguf"
RATE = 16000
_NOT_AVAILABLE = 7  # No new partial transcript in this event.


class _Backend(ct.Structure):
    _fields_ = [("backend", ct.c_char_p), ("device", ct.c_int), ("threads", ct.c_int)]


def _load():
    if not LIBRARY.exists():
        raise FileNotFoundError("Соберите audio.cpp через holostark setup mic")
    lib = ct.CDLL(str(LIBRARY))
    handle = ct.c_void_p
    out = ct.POINTER(handle)
    string = ct.c_char_p
    chars_out = ct.POINTER(string)

    def bind(name, result, *args):
        fn = getattr(lib, "audiocpp_" + name)
        fn.argtypes = args
        fn.restype = result
        setattr(lib, name, fn)

    bind("abi_version", ct.c_uint32)
    abi = lib.abi_version()
    if not 0x0700 <= abi < 0x10000:
        raise RuntimeError(f"Unsupported audio.cpp ABI {abi:#x}")
    bind("last_error", string)
    bind("registry_create", ct.c_int, string, out)
    bind("model_load", ct.c_int, handle, string, handle, handle, out)
    bind("options_create", handle)
    bind("options_set", ct.c_int, handle, string, string)
    bind("session_create", ct.c_int, handle, string, string, ct.POINTER(_Backend), handle, out)
    bind("stream_start", ct.c_int, handle, handle)
    bind("stream_push", ct.c_int, handle, ct.POINTER(ct.c_float), ct.c_size_t, ct.c_int,
         ct.c_int, ct.c_int64, out)
    bind("event_as_result", handle, handle)
    bind("stream_finish", ct.c_int, handle, out)
    bind("result_text", ct.c_int, handle, chars_out, chars_out)
    for name in ("registry", "model", "options", "session", "event", "result"):
        bind(name + "_free", None, handle)
    return lib


class GigaAM(IRecognitionProvider):
    """One reusable session. Serialize calls and close when the client disconnects."""

    def __init__(self):
        if not WEIGHTS.is_file():
            raise FileNotFoundError(f"Не найдена модель {WEIGHTS}")
        lib = self._lib = _load()
        self._session = ct.c_void_p()
        self._active = False
        # The session internally retains its registry and model.
        with ExitStack() as stack:
            registry, model = ct.c_void_p(), ct.c_void_p()
            self._check(lib.registry_create(None, ct.byref(registry)))
            stack.callback(lib.registry_free, registry)
            self._check(lib.model_load(registry, os.fsencode(WEIGHTS), None, None, ct.byref(model)))
            stack.callback(lib.model_free, model)
            options = lib.options_create()
            if not options:
                raise MemoryError("Could not allocate audio.cpp session options")
            stack.callback(lib.options_free, options)
            self._check(lib.options_set(options, b"gigaam_asr.future_context_ms", b"320"))
            backend = _Backend(b"cpu", 0, 5)
            self._check(lib.session_create(model, b"asr", b"streaming", ct.byref(backend),
                                           options, ct.byref(self._session)))
            self._release = weakref.finalize(self, lib.session_free, self._session)

    def _check(self, status):
        if status:
            raise RuntimeError(self._lib.last_error().decode("utf-8", errors="replace"))

    def _text(self, result):
        text = ct.c_char_p()
        status = self._lib.result_text(result, ct.byref(text), None)
        if status == _NOT_AVAILABLE:
            return ""
        self._check(status)
        return (text.value or b"").decode("utf-8")

    def start(self):
        """Begin a new utterance, discarding any previous unfinished one."""
        if not self._release.alive:
            raise RuntimeError("GigaAM session closed")
        self._active = False
        self._check(self._lib.stream_start(self._session, None))
        self._offset = 0
        self._partial = ""
        self._active = True

    def push(self, samples: Samples) -> str:
        """Consume mono 16 kHz PCM and return the entire partial transcript."""
        if not self._active:
            raise RuntimeError("Call start() before push()")
        pcm = np.asarray(samples, dtype=np.float32, order="C")
        if pcm.ndim != 1 or not np.isfinite(pcm).all():
            raise ValueError("Expected finite 1D mono audio")
        if not pcm.size:
            return self._partial
        event = ct.c_void_p()
        ptr = pcm.ctypes.data_as(ct.POINTER(ct.c_float))
        self._check(self._lib.stream_push(self._session, ptr, pcm.size, RATE, 1, self._offset,
                                          ct.byref(event)))
        self._offset += pcm.size
        if event:
            try:
                # The event contains a delta. Spaces across chunks are meaningful.
                self._partial += self._text(self._lib.event_as_result(event))
            finally:
                self._lib.event_free(event)
        return self._partial

    def finish(self) -> str:
        """Flush the encoder and return the authoritative cumulative text."""
        if not self._active:
            raise RuntimeError("Call start() before finish()")
        self._active = False
        result = ct.c_void_p()
        self._check(self._lib.stream_finish(self._session, ct.byref(result)))
        try:
            return self._text(result).strip()
        finally:
            self._lib.result_free(result)

    def close(self):
        self._active = False
        self._release()
