"""Exercise streaming and server-side activation without a microphone or model downloads."""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from src.asr import live_signal
from src.asr.audio_cpp import LIBRARY
from src.asr.mask import Detection, IWakeDetector
from src.asr.wakeword import AudioCppWakeDetector, WakePrefix
from src.holostark.config import ConsoleConfig
from src.holostark.launcher import models
from src.holostark.launcher.models import JarvisModel
from src.holostark.registry import build_registry


class Detector(IWakeDetector):
    def __init__(self, hit="push"):
        self.hit = hit
        self.closed = False
        self.events = []

    def reset(self):
        self.events.append("reset")
        self.samples = 0

    def push(self, samples):
        assert samples.dtype == np.float32 and samples.ndim == 1
        self.samples += len(samples)
        self.events.append("push")
        return [Detection(self.samples, .99)] if self.hit == "push" else []

    def finish(self):
        self.events.append("finish")
        return [Detection(self.samples, .99)] if self.hit == "tail" else []

    def close(self):
        self.closed = True


def test_prefix_is_bounded_and_flushes_only_once():
    detector = Detector("tail")
    prefix = WakePrefix(detector)
    prefix.start(np.zeros(512, np.float32))
    prefix.push(np.ones(48000, np.float32))
    prefix.push(np.ones(300, np.float32))
    assert detector.samples == 28000
    assert prefix.finish()
    assert detector.events == ["reset", "push", "push", "finish"]
    detector.hit = None
    prefix.start(np.ones(290, np.float32))
    assert not prefix.finish()
    assert detector.samples == 290


def listener(monkeypatch, detector, transcript, **decision):
    monkeypatch.setattr(live_signal, "VoiceActivity", lambda: lambda x: float(x[0] != 0))
    profile = SimpleNamespace(verify=Mock(return_value=decision), verify_wake=Mock(return_value=decision))
    asr = Mock()
    asr.finish.return_value = transcript
    return live_signal.Listener(profile, "dialogue", False, lambda: asr, wake_factory=lambda: detector)


@pytest.mark.parametrize("address", ["Джарвиш", "Джавис", "Джарви", "Java", "Привет, Джарвис"])
def test_acoustic_hit_precedes_silence_and_preserves_command(monkeypatch, address):
    detector = Detector()
    engine = listener(monkeypatch, detector, address + ", стоп!", matched=True)
    engine.feed(bytes(4 * 512 * 2))
    engine.feed(np.full(20 * 512, 1800, "<i2").tobytes())
    assert detector.samples == 7 * 512  # VAD preroll and the three onset frames
    engine.profile.verify_wake.assert_not_called()
    engine.asr.start.assert_not_called()
    event, _ = engine.feed(bytes(21 * 512 * 2))
    assert event["wake"] and event["text"] == "Джарвис, стоп!"
    engine.profile.verify_wake.assert_called_once()
    engine.close()
    assert detector.closed
    engine.asr.close.assert_called_once()


@pytest.mark.parametrize("hit,transcript,expected", [
    ("tail", "Джарви, ответь", True),
    ("push", "Расскажи про Джарвиса", False),
    ("push", "Посмотри журнал", False),
    (None, "Java, ответь", False),
    (None, "Джарвис, ответь", True),
])
def test_only_leading_names_and_verified_text_fallback(monkeypatch, hit, transcript, expected):
    engine = listener(monkeypatch, Detector(hit), transcript, matched=True)
    block = np.repeat([2000, 0], [20 * 512, 21 * 512]).astype("<i2").tobytes()
    event, _ = engine.feed(block)
    assert event["wake"] is expected
    engine.close()


def test_acoustic_hit_cannot_authorize_a_command(monkeypatch):
    detector = Detector()
    engine = listener(monkeypatch, detector, "Джарвис, покажи доску", matched=False)
    block = np.repeat([2000, 0], [20 * 512, 21 * 512]).astype("<i2").tobytes()
    meter, = engine.feed(block)
    assert meter["type"] == "meter" and meter["text"] == ""
    engine.asr.start.assert_not_called()
    engine.profile.verify_wake.return_value = dict(matched=True, name_only=True)
    event, _ = engine.feed(block)
    assert event["wake"] and event["text"] == "Джарвис"
    engine.close()


@pytest.mark.parametrize("mode", ["enroll", "noise"])
def test_enrollment_and_background_checks_skip_detector(monkeypatch, mode):
    monkeypatch.setattr(live_signal, "VoiceActivity", Mock())
    factory = Mock(side_effect=AssertionError)
    engine = live_signal.Listener(Mock(), mode, False, Mock(), wake_factory=factory)
    engine.close()
    factory.assert_not_called()


@pytest.mark.skipif(not (JarvisModel().path.is_file() and LIBRARY.is_file()),
                    reason="Needs an installed Jarvis v2 GGUF and audio.cpp")
def test_native_silence_and_session_reuse():
    detector = AudioCppWakeDetector(JarvisModel().verified())
    try:
        for _ in range(2):
            detector.reset()
            for _ in range(80):
                assert detector.push(np.zeros(512, np.float32)) == []
            assert detector.finish() == []
        with pytest.raises(RuntimeError):
            detector.finish()
    finally:
        detector.close()
    detector.close()
    with pytest.raises(RuntimeError):
        detector.reset()


def test_registry_prefers_an_explicit_wake_plugin_and_loads_weights_lazily(tmp_path, monkeypatch):
    monkeypatch.setattr(models, "ROOT", tmp_path)
    monkeypatch.delenv("HOLOSTARK_PLUGINS", raising=False)
    assert build_registry(ConsoleConfig()).describe()["wake"] == {}
    model = JarvisModel()
    model.path.parent.mkdir(parents=True)
    model.path.write_bytes(b"broken")
    registry = build_registry(ConsoleConfig())
    assert list(registry.describe()["wake"]) == ["jarvis-v2"]
    with pytest.raises(RuntimeError, match="SHA-256"):
        registry.create("wake")
    plugin = SimpleNamespace(register=lambda r: r.add("wake", "mine", "My detector", Detector))
    monkeypatch.setitem(sys.modules, "sample_detector", plugin)
    monkeypatch.setenv("HOLOSTARK_PLUGINS", "sample_detector")
    registry = build_registry(ConsoleConfig())
    assert list(registry.describe()["wake"]) == ["mine"]
    assert isinstance(registry.create("wake"), Detector)


def test_recognizer_with_its_own_detector_skips_duplicate_model(monkeypatch):
    class IntegratedRecognizer:
        handles_wake_word = True
        close = Mock()

    monkeypatch.setattr(live_signal, "VoiceActivity", Mock())
    factory = Mock(side_effect=AssertionError)
    engine = live_signal.Listener(Mock(), "dialogue", False, IntegratedRecognizer, wake_factory=factory)
    engine.close()
    factory.assert_not_called()
    IntegratedRecognizer.close.assert_called_once()
