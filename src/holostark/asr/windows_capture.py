"""WASAPI helper for Windows and WSL.

Use a dedicated stdin pipe. EOF (or a byte on that pipe) stops both inputs.
stdout is raw PCM16LE at 16 kHz with interleaved mic and render reference,
320 pairs per write.
"""
import argparse
from collections import deque
import json
import os
from pathlib import Path
import queue
import sys
import threading
import time

# WSL starts py.exe with -I -S so only the isolated Windows target is visible.
# Native Windows uses the caller's virtual environment with the capture extra.
if sys.platform == "win32" and sys.flags.no_site:
    target = Path(os.environ["LOCALAPPDATA"]) / "HoloStark" / "voice" / sys.implementation.cache_tag
    if sys.argv[1:] == ["--inventory"]:
        from importlib.metadata import distributions

        installed = {pkg.name: pkg.version for pkg in distributions(path=[str(target)])}
        print(json.dumps({"target": str(target), "installed": installed}))
        sys.exit(0)
    sys.path.insert(0, str(target))

import numpy as np
import soxr

RATE = 16000
FRAMES = 320
STEP = FRAMES / RATE


def devices(pa):
    mic = pa.get_default_wasapi_device(d_in=True)
    loop = pa.get_default_wasapi_loopback()
    if mic["isLoopbackDevice"] or not loop["isLoopbackDevice"]:
        raise RuntimeError("Unexpected WASAPI input device")
    return {"mic": mic, "loopback": loop}


def open_input(pa, device, destination, stop):
    import pyaudiowpatch as pyaudio

    def callback(data, frames, timing, flags):
        if stop.is_set():
            return None, pyaudio.paComplete
        try:
            destination.put_nowait((time.perf_counter(), data))
        except queue.Full:
            # Drop a stale block if the WSL receiver stalls.
            try:
                destination.get_nowait()
            except queue.Empty:
                pass
            destination.put_nowait((time.perf_counter(), data))
        return None, pyaudio.paContinue

    rate = int(device["defaultSampleRate"])
    return pa.open(input=True, format=pyaudio.paFloat32, rate=rate,
                   channels=device["maxInputChannels"], frames_per_buffer=round(rate * STEP),
                   input_device_index=device["index"], stream_callback=callback)


def mono(data, channels):
    return np.frombuffer(data, dtype="<f4").reshape(-1, channels).mean(axis=1)


class Mixer:
    def __init__(self, mic, loopback):
        self.rate = int(mic["defaultSampleRate"])
        self.render_rate = int(loopback["defaultSampleRate"])
        self.mic_channels = mic["maxInputChannels"]
        self.render_channels = loopback["maxInputChannels"]
        self.render = deque(maxlen=32)
        self.resampler = soxr.ResampleStream(self.rate, RATE, 2, quality="LQ")
        self.tail = bytearray()

    def feed(self, stamp, raw):
        mic = mono(raw, self.mic_channels)
        # AEC must receive the reference before the microphone echo. Allow
        # one extra period for jitter between the two independent callbacks.
        target = stamp + STEP
        while self.render and self.render[0][0] < target - STEP:
            self.render.popleft()
        if self.render and self.render[0][0] <= target + STEP:
            _, data = self.render.popleft()
            ref = mono(data, self.render_channels)
            if self.rate != self.render_rate:
                ref = soxr.resample(ref, self.render_rate, self.rate, quality="LQ")
            if len(ref) != len(mic):
                ref = np.pad(ref[:len(mic)], (0, max(0, len(mic) - len(ref))))
        else:
            # Silent render endpoints may stop delivering WASAPI packets.
            ref = np.zeros_like(mic)
        signal = self.resampler.resample_chunk(np.column_stack((mic, ref)))
        self.tail.extend(np.clip(np.rint(signal * 32768), -32768, 32767).astype("<i2").tobytes())
        while len(self.tail) >= FRAMES * 4:
            yield bytes(self.tail[:FRAMES * 4])
            del self.tail[:FRAMES * 4]


def watch_pipe(stop):
    try:
        os.read(0, 1)
    finally:
        stop.set()
        # Even if the reader no longer drains stdout or a device driver
        # hangs on close, never leave the Windows process recording.
        time.sleep(1.5)
        os._exit(0)


def capture(pa, endpoints, stop):
    mic, playback = queue.Queue(32), queue.Queue(32)
    mixer = Mixer(**endpoints)
    render_stream = open_input(pa, endpoints["loopback"], playback, stop)
    mic_stream = open_input(pa, endpoints["mic"], mic, stop)
    last = time.perf_counter()
    while not stop.is_set():
        try:
            stamp, raw = mic.get(timeout=.05)
        except queue.Empty:
            if time.perf_counter() - last > 3:
                raise RuntimeError("No audio from the microphone for three seconds")
            continue
        last = time.perf_counter()
        if not mic_stream.is_active() or not render_stream.is_active():
            raise RuntimeError("A WASAPI endpoint stopped")
        if stop.wait(max(0, stamp + 2 * STEP - last)):
            break
        while True:
            try:
                mixer.render.append(playback.get_nowait())
            except queue.Empty:
                break
        for block in mixer.feed(stamp, raw):
            sys.stdout.buffer.write(block)
            sys.stdout.buffer.flush()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="Print endpoint metadata without recording")
    args = parser.parse_args()
    import pyaudiowpatch as pyaudio

    stop = threading.Event()
    if not args.list:
        if sys.stdin.isatty() or sys.stdout.isatty():
            parser.error("Capture requires piped stdin and stdout")
        threading.Thread(target=watch_pipe, args=(stop,), daemon=True).start()
    with pyaudio.PyAudio() as pa:
        endpoints = devices(pa)
        if args.list:
            print(json.dumps({key: dict(name=d["name"], rate=int(d["defaultSampleRate"]),
                                        channels=d["maxInputChannels"])
                              for key, d in endpoints.items()}))
        elif not stop.is_set():
            capture(pa, endpoints, stop)


if __name__ == "__main__":
    try:
        main()
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    except Exception as exc:
        print(f"WASAPI capture: {exc}", file=sys.stderr)
        sys.exit(1)
