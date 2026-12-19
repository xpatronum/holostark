"""Shared audio.cpp C ABI and CPU streaming session for microphone providers."""

import ctypes as ct
from contextlib import ExitStack
import os
from pathlib import Path
import weakref

import numpy as np

from src.holostark.launcher.native import mic_library
from src.holostark.launcher.platform import system_name
from .mask import Samples


LIBRARY = mic_library(system_name())
RATE = 16000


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
    pcm = ct.POINTER(ct.c_float)
    sample = ct.POINTER(ct.c_int64)
    bind("request_create", handle)
    bind("request_set_audio", ct.c_int, handle, pcm, ct.c_size_t, ct.c_int, ct.c_int)
    bind("request_set_option", ct.c_int, handle, string, string)
    bind("event_voice_activity_count", ct.c_size_t, handle)
    bind("event_voice_activity", ct.c_int, handle, ct.c_size_t, ct.POINTER(ct.c_int), sample, pcm)
    bind("result_segment_count", ct.c_size_t, handle)
    bind("result_segment", ct.c_int, handle, ct.c_size_t, sample, sample, pcm, chars_out)
    for name in ("registry", "model", "options", "session", "event", "result", "request"):
        bind(name + "_free", None, handle)
    return lib


class AudioStream:
    """Serialize calls on the microphone worker. Each session retains its model."""

    def __init__(self, weights: Path, task: bytes, threads: int,
                 options: dict[bytes, bytes] | None = None):
        if not weights.is_file():
            raise FileNotFoundError(f"Не найдена модель {weights}")
        lib = self._lib = _load()
        self._session = ct.c_void_p()
        self._active = False
        # The session internally retains its registry and model.
        with ExitStack() as stack:
            registry, model = ct.c_void_p(), ct.c_void_p()
            self._check(lib.registry_create(None, ct.byref(registry)))
            stack.callback(lib.registry_free, registry)
            self._check(lib.model_load(registry, os.fsencode(weights), None, None, ct.byref(model)))
            stack.callback(lib.model_free, model)
            settings = lib.options_create()
            if not settings:
                raise MemoryError("Could not allocate audio.cpp session options")
            stack.callback(lib.options_free, settings)
            for key, value in (options or {}).items():
                self._check(lib.options_set(settings, key, value))
            backend = _Backend(b"cpu", 0, threads)
            self._check(lib.session_create(model, task, b"streaming", ct.byref(backend),
                                           settings, ct.byref(self._session)))
            self._release = weakref.finalize(self, lib.session_free, self._session)

    def _check(self, status):
        if status:
            raise RuntimeError((self._lib.last_error() or b"audio.cpp error").decode("utf-8", errors="replace"))

    def _start(self, request=None):
        """Begin a new utterance, discarding any previous unfinished one."""
        if not self._release.alive:
            raise RuntimeError("audio.cpp session closed")
        self._active = False
        self._check(self._lib.stream_start(self._session, request))
        self._offset = 0
        self._active = True

    def _push(self, samples: Samples):
        if not self._active:
            raise RuntimeError("Start the stream before push()")
        pcm = np.asarray(samples, dtype=np.float32, order="C")
        if pcm.ndim != 1 or not np.isfinite(pcm).all():
            raise ValueError("Expected finite 1D mono audio")
        if not pcm.size:
            return None
        event = ct.c_void_p()
        ptr = pcm.ctypes.data_as(ct.POINTER(ct.c_float))
        self._check(self._lib.stream_push(self._session, ptr, pcm.size, RATE, 1, self._offset,
                                          ct.byref(event)))
        self._offset += pcm.size
        return event

    def _finish(self):
        if not self._active:
            raise RuntimeError("Start the stream before finish()")
        self._active = False
        result = ct.c_void_p()
        self._check(self._lib.stream_finish(self._session, ct.byref(result)))
        return result

    def close(self):
        self._active = False
        self._release()
