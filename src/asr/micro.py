"""Local streaming microWakeWord model for the Russian name 'Jarvis'."""
import json
from pathlib import Path

import numpy as np

from .mask import Detection, IWakeLocator, Samples, WakeMatch

HOP = 160
RATE = 16000
# The listener retains about 220 ms before speech. Align that onset with
# the training windows and limit the search to the start of the command.
LEAD = 9600
PREFIX = 41600  # 2.6 s, including possible playback before the name.


class MicroWakeDetector(IWakeLocator):
    """Streaming microWakeWord with an utterance-dependent decision at flush."""

    prefix_samples = PREFIX

    def __init__(self, path: Path, threshold: float | None = None):
        config = path.with_suffix(".json")
        metadata = json.loads(config.read_text(encoding="utf-8")) if config.exists() else {"micro": {}}
        micro = metadata.get("micro") if isinstance(metadata, dict) else None
        if not isinstance(micro, dict) or micro.get("feature_step_size", 10) != 10:
            raise ValueError("Expected 10 ms microWakeWord features")
        window = micro.get("sliding_window_size", 6)
        if type(window) is not int or not 1 <= window <= 30:
            raise ValueError("Invalid microWakeWord smoothing window")
        if threshold is None:
            threshold = float(micro.get("probability_cutoff", .6))
            quiet = float(micro.get("quiet_probability_cutoff", threshold))
            aec_quiet = float(micro.get("aec_quiet_probability_cutoff", quiet))
        else:
            quiet = aec_quiet = threshold
        if not (0 < quiet <= threshold < 1 and 0 < aec_quiet <= threshold):
            raise ValueError("Invalid microWakeWord threshold")

        # Keep optional dependencies out of the default audio.cpp path.
        from ai_edge_litert.interpreter import Interpreter
        from pymicro_features import MicroFrontend

        self.threshold, self.window = threshold, window
        self.quiet_threshold = quiet
        self.aec_quiet_threshold = aec_quiet
        self._signal = None
        self._data = path.read_bytes()
        self._interpreter, self._frontend = Interpreter, MicroFrontend
        model = self._new_stream()
        inp, = model.get_input_details()
        out, = model.get_output_details()
        if (tuple(inp["shape"]) != (1, 3, 40) or tuple(out["shape"]) != (1, 1)
                or inp["dtype"] != np.int8 or out["dtype"] != np.uint8
                or inp["quantization"][0] <= 0 or out["quantization"][0] <= 0):
            raise ValueError("Expected a streaming 3-frame int8/uint8 microWakeWord model")
        self._input, self._output = inp, out

    def reset(self) -> None:
        if not self._data:
            raise RuntimeError("Wake detector is closed")
        self._model = self._new_stream()
        self._extractor = self._frontend()
        self._signal = np.zeros(PREFIX, dtype=np.float32)
        self._size = self._processed = 0
        self._scores = []
        self._rows = []
        self.match = WakeMatch(0., self.threshold)
        self._consume(np.zeros(LEAD, dtype=np.float32))

    def _consume(self, samples: Samples) -> None:
        # The frontend advances by 10 ms and the model consumes three rows
        # at a time. Both states span packets, never utterances.
        pcm = np.clip(samples * 32768, -32768, 32767).astype("<i2")
        scale, zero = self._input["quantization"]
        output_scale, output_zero = self._output["quantization"]
        for block in pcm.reshape(-1, HOP):
            row = self._extractor.process_samples(block.tobytes()).features
            if row:
                self._rows.append(row)
            if len(self._rows) == 3:
                features = np.asarray(self._rows, dtype=np.float32)
                frame = np.clip(features / scale + zero, -128, 127).astype(np.int8)
                self._model.set_tensor(self._input["index"], frame[None])
                self._model.invoke()
                raw = int(self._model.get_tensor(self._output["index"])[0, 0])
                self._scores.append((raw - output_zero) * output_scale)
                self._rows.clear()

    def push(self, samples: Samples) -> list[Detection]:
        if self._signal is None:
            raise RuntimeError("Call reset before push")
        if samples.ndim != 1 or not np.isfinite(samples).all():
            raise ValueError("Expected finite mono samples")
        count = min(PREFIX - self._size, len(samples))
        self._signal[self._size:self._size + count] = samples[:count]
        self._size += count
        end = self._size - self._size % HOP
        self._consume(self._signal[self._processed:end])
        self._processed = end
        # The quiet-room threshold depends on the whole opening. Decide at flush.
        return []

    def _flush(self, echo_cancelled: bool) -> WakeMatch:
        if self._signal is None:
            raise RuntimeError("Call reset before finish")
        try:
            if self._size:
                self._consume(self._signal[self._processed:])
                cutoff = self._cutoff(self._signal[:self._size], echo_cancelled=echo_cancelled)
                self.match = self._match(self._scores, cutoff)
            return self.match
        finally:
            self._release()

    def finish(self) -> list[Detection]:
        match = self._flush(self.echo_cancelled)
        return [Detection(self._size, match.score)] if match.detected else []

    def _release(self) -> None:
        self._signal = self._model = self._extractor = self._rows = self._scores = None

    def close(self) -> None:
        self._release()
        self._data = b""

    def _new_stream(self):
        # Stateful TFLite resource variables must never cross utterances or users.
        model = self._interpreter(model_content=self._data, num_threads=1)
        model.allocate_tensors()
        return model

    def _cutoff(self, signal: Samples, *, echo_cancelled: bool = False) -> float:
        # Compare upper and lower frame energies, not absolute microphone gain.
        # Low dynamic range (continuous playback) keeps the regular threshold.
        frame = RATE // 50
        count = min(len(signal) // frame, 80)
        quiet = self.quiet_threshold
        if echo_cancelled and self.aec_quiet_threshold is not None:
            quiet = self.aec_quiet_threshold
        if count < 10 or quiet == self.threshold:
            return self.threshold
        frames = signal[:count * frame].reshape(count, frame)
        levels = np.sqrt(np.mean(np.square(frames), axis=1))
        floor, peak = np.percentile(levels, [10, 95])
        return quiet if peak > max(.001, 10 * floor) else self.threshold

    def locate(self, audio: Samples, *, echo_cancelled: bool = False) -> WakeMatch:
        self.reset()
        self.push(audio[:PREFIX])
        return self._flush(echo_cancelled)

    def _match(self, scores, cutoff: float) -> WakeMatch:
        # Discard partial initial state before a complete name can be present.
        smooth = np.convolve(scores, np.ones(self.window) / self.window, mode="valid")
        peaks = smooth[44 - self.window:]
        # Prefer an opening trigger. For a late trigger, remove preceding
        # playback from ASR while retaining the training context and consonants.
        first = int(np.argmax(peaks >= cutoff))
        offset = max(0, (44 + first - 78) * 3 * HOP)
        # Reserve the quiet-room boost for an opening name. A weak peak well
        # inside an ordinary question can otherwise restart an expired chat.
        # The listener separately checks a louder voice over background audio.
        if offset >= 600 * RATE // 1000:
            cutoff = self.threshold
        return WakeMatch(float(peaks.max()), cutoff, offset)
