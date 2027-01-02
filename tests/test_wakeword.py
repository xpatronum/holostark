"""Exercise streaming and server-side activation without a microphone or model downloads."""

from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from holostark.asr import live_signal
from holostark.asr.mask import Detection, IWakeDetector
from holostark.asr.wakeword import WakePrefix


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


def speech(frames=20):
    signal = np.tile([1800, -1800], 256 * frames).astype("<i2").tobytes()
    return signal + bytes(21 * 512 * 2)


def listener(detector, transcript, *, name=None, profile=None):
    asr = Mock()
    asr.finish.return_value = transcript
    return live_signal.Listener(profile, "dialogue", False, lambda: asr,
                                wake_factory=(lambda: detector) if detector else None,
                                wake_name=name)


@pytest.mark.parametrize("hit", ["tail", "push", None])
def test_detector_gates_full_audio_even_if_transcript_would_match(hit):
    detector = Detector(hit)
    engine = listener(detector, "Какой сегодня день?", name="Рэй")
    engine.asr.handles_wake_word = True
    events = engine.feed(speech(75))
    event, meter = events
    assert meter["type"] == "meter" and not engine.done
    assert detector.samples == 28000
    assert detector.events == ["reset", "push", "finish"]
    assert event["matched"] is None and event["score"] is None
    if hit:
        assert event["wake"] and event["text"] == "Какой сегодня день?"
        engine.asr.finish.assert_called_once()
        engine.asr.start.assert_called_once()
        engine.asr.start_verified.assert_not_called()
    else:
        assert not event["wake"] and not event["text"]
        engine.asr.finish.assert_not_called()
        engine.asr.push.assert_not_called()
        # Even the configured name cannot trigger a fallback on a second miss.
        engine.asr.finish.return_value = "Рэй, остановись"
        assert not engine.feed(speech())[0]["wake"]
        engine.asr.start_verified.assert_not_called()
    engine.close()
    assert detector.closed
    engine.asr.close.assert_called_once()


def test_denied_voice_never_reaches_detector_or_stt_and_name_only_cannot_run_a_command():
    detector = Detector()
    profile = SimpleNamespace(verify_wake=Mock(return_value=dict(matched=False)))
    engine = listener(detector, "Рэй, покажи доску", name="Рэй", profile=profile)
    meter, = engine.feed(speech())
    assert meter["type"] == "meter" and not meter["text"]
    assert not detector.events
    engine.asr.start_verified.assert_not_called()
    profile.verify_wake.return_value = dict(matched=True, name_only=True)
    event, _ = engine.feed(speech())
    assert event["wake"] and event["text"] == "Рэй"
    engine.asr.finish.assert_not_called()
    engine.close()


def test_followup_skips_only_detector_and_rechecks_speaker():
    detector = Detector(None)
    profile = SimpleNamespace(verify_follow_up=Mock(side_effect=[dict(matched=False), dict(matched=True)]))
    engine = listener(detector, "Подожди", profile=profile)
    meter, = engine.feed(speech(), follow_up=True)
    assert meter["type"] == "meter"
    engine.asr.start_follow_up.assert_not_called()
    event, _ = engine.feed(speech(), follow_up=True)
    assert event["follow_up"] and not event["wake"] and event["matched"]
    assert not detector.events
    engine.asr.start_follow_up.assert_called_once()
    assert profile.verify_follow_up.call_count == 2
    engine.close()


@pytest.mark.parametrize("name,transcript,expected", [
    ("Окей, Луна", "ОКЕЙ ЛУНА, погода", True),
    ("Окей, Луна", "Покажи Луну", False),
    ("Окей, Луна", "Окей, Лунатик", False),
    ("Café", "CAFÉ, hello", True),
    ("Луна", "Джарвис, привет", False),
])
def test_configured_name_requires_leading_words(name, transcript, expected):
    engine = listener(None, transcript, name=name)
    event, _ = engine.feed(speech())
    assert event["wake"] is expected
    assert not event["manual"] and not engine.done
    engine.close()


def test_manual_accepts_one_utterance_only():
    engine = listener(None, "Заметка")
    event, = engine.feed(speech() * 2, follow_up=True)
    assert engine.done and event["manual"] and not event["follow_up"] and not event["wake"]
    assert event["matched"] is None
    assert engine.feed(speech()) == []
    engine.asr.finish.assert_called_once()
    engine.close()


@pytest.mark.parametrize("mode", ["enroll", "noise"])
def test_enrollment_and_background_checks_skip_detector(mode):
    factory = Mock(side_effect=AssertionError)
    asr = Mock()
    engine = live_signal.Listener(Mock(), mode, False, asr, wake_factory=factory)
    engine.close()
    factory.assert_not_called()
    if mode == "noise":
        asr.assert_not_called()


def test_local_gate_rejects_dc_and_silence_and_honors_configured_floor():
    frame = np.tile([.01, -.01], 256).astype(np.float32)
    assert live_signal.VoiceActivity(-44)(frame)
    assert not live_signal.VoiceActivity(-37)(frame)
    for value in (0, .5):
        assert not live_signal.VoiceActivity(-80)(np.full(512, value, dtype=np.float32))


def test_detector_setup_failure_releases_recognizer_without_fallback():
    asr = Mock()
    with pytest.raises(RuntimeError, match="unavailable"):
        live_signal.Listener(None, "dialogue", False, lambda: asr,
                             wake_factory=Mock(side_effect=RuntimeError("unavailable")))
    asr.close.assert_called_once()
    asr.start_verified.assert_not_called()
