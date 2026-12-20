"""Detector parity and open-microphone behavior on synthetic audio."""

from unittest.mock import Mock

import numpy as np
import pytest

from src.asr import live_signal, micro
from src.asr.live_signal import FRAME, Listener
from src.asr.mask import Detection, IWakeLocator, WakeMatch
from src.asr.wakeword import MicroWakeDetector, WakePrefix
from src.holostark.launcher.platform import ROOT


class Locator(IWakeLocator):
    threshold = .43

    def reset(self):
        self.samples = 0

    def push(self, samples):
        self.samples += len(samples)
        return []

    def finish(self):
        self.match = WakeMatch(.81, self.threshold)
        return [Detection(self.samples, self.match.score)]

    def locate(self, audio, *, echo_cancelled=False):
        return self.match

    def close(self):
        pass


@pytest.fixture
def listener(monkeypatch):
    monkeypatch.setattr(live_signal, "VoiceActivity", lambda: lambda x: float(x[0] != 0))
    asr = Mock()
    asr.push.return_value = ""
    engine = Listener(None, "dialogue", False, lambda: asr, wake_factory=Locator)
    try:
        yield engine
    finally:
        engine.close()


@pytest.mark.parametrize("text,expected", [
    ("И жарвис. Стоп.", "Джарвис. Стоп."),
    ("Сервис, стоп.", "Джарвис, стоп."),
    ("включи свет", "Джарвис, включи свет"),
    ("Он сказал Джарвис.", ""),
    ("", ""),
])
def test_micro_wake_recovers_missed_names_without_claiming_identity(listener, text, expected):
    listener.asr.finish.return_value = text
    event, meter = listener.feed(b"\x00\x10" * FRAME * 12 + bytes(21 * FRAME * 2))
    assert not event["matched"] and not event["speaker_verification"]
    assert not meter["text"] and event["text"] == expected
    assert event["wake"] is bool(expected)


def test_no_profile_rejects_enrollment():
    with pytest.raises(ValueError):
        Listener(None, "enroll", False)


@pytest.mark.parametrize("text", ["Подожди", "Стоп", "Джарус", "Джарвис, пауза"])
def test_short_control_binds_to_the_turn_at_onset(listener, text):
    listener.asr.finish.return_value = text
    listener.feed(b"\x00\x10" * FRAME, interrupt_id="current")
    event, _ = listener.feed(b"\x00\x10" * FRAME * 3 + bytes(21 * FRAME * 2), interrupt_id="next")
    assert event["_interrupt_id"] == "current"
    assert event["_interrupt_text"] == (live_signal.canonical_call(text) or text)
    if not event["wake"]:
        assert not event["text"]


def test_short_noises_cannot_activate_a_request(listener):
    listener.asr.finish.return_value = "Джарвис, открой доску"
    meter, = listener.feed(b"\x00\x10" * FRAME * 4 + bytes(21 * FRAME * 2), interrupt_id="current")
    assert meter["type"] == "meter" and not meter["text"]


def test_open_mode_hides_unauthorized_background(monkeypatch):
    monkeypatch.setattr(live_signal, "VoiceActivity", lambda: lambda x: float(x[0] != 0))
    asr = Mock()
    asr.push.return_value = asr.finish.return_value = "Посторонняя речь."
    listener = Listener(None, "dialogue", False, lambda: asr)
    try:
        meter, = listener.feed(b"\x00\x10" * FRAME * 12)
        event, _ = listener.feed(bytes(21 * FRAME * 2), follow_up="new")
        assert not meter["text"] and not event["text"] and not event["follow_up"]
        assert "_follow_up" not in event
    finally:
        listener.close()


@pytest.mark.parametrize("metadata", [
    '{}',
    '{"micro":{"feature_step_size": 30}}',
    '{"micro":{"probability_cutoff": 0.4, "quiet_probability_cutoff": 0.6}}',
    '{"micro":{"sliding_window_size": 0}}',
])
def test_bad_metadata_rejected_before_loading_model(tmp_path, metadata):
    path = tmp_path / "voice.tflite"
    path.with_suffix(".json").write_text(metadata)
    with pytest.raises(ValueError):
        MicroWakeDetector(path)


def test_native_micro_stream_is_bounded_and_independent_of_chunk_size():
    path = ROOT / ".models/wakeword/ru_jarvis.tflite"
    if not path.is_file():
        pytest.skip("Optional Russian microWakeWord model")
    pytest.importorskip("pymicro_features")
    pytest.importorskip("ai_edge_litert.interpreter")
    detector = MicroWakeDetector(path)
    try:
        random = np.random.default_rng(42).normal(0, .05, micro.PREFIX + 16000).astype(np.float32)
        baseline = detector.locate(random)
        stream = WakePrefix(detector)
        stream.start(random[:37])
        for start in range(37, len(random), 511):
            stream.push(random[start:start + 511])
        assert stream.finish() == baseline.detected and detector.match == baseline
        assert detector._size == micro.PREFIX
        with pytest.raises(RuntimeError):
            detector.finish()
        stream.start(np.zeros(18000, dtype=np.float32))
        assert not stream.finish()
    finally:
        detector.close()
    with pytest.raises(RuntimeError):
        detector.reset()


def test_foreground_keeps_a_second_loud_speaker_and_ignores_late_onsets():
    audio = np.repeat(np.array([.01, .1, .01, .09], np.float32), 16000)
    candidate = live_signal._foreground(audio)
    np.testing.assert_array_equal(candidate[-16000:], audio[-16000:])
    assert live_signal._foreground(np.pad(audio, (32000, 0))) is None


def test_late_wake_redecodes_only_the_detected_segment():
    listener = object.__new__(live_signal.Listener)
    locator = Mock(spec=IWakeLocator)
    locator.match = WakeMatch(.42, .18, 8000)
    listener.echo = None
    listener.asr = Mock()
    listener.asr.finish.return_value = "Назови время."
    samples = np.full(36000, .1, np.float32)
    audio, text, call, details = listener._address(samples, "Фильм. Назови время.", locator)
    assert len(audio) == len(samples) - 8000
    assert call == "Джарвис, Назови время." and text == "Назови время."
    assert details == dict(wake_source="audio", wake_score=.42, wake_threshold=.18)
    listener.asr.start.assert_called_once()


@pytest.mark.parametrize("original,redecoded,expected", [
    ("Звучит фильм. Джавис, открой окно.", "Джарвис, открой окно.", "Джарвис, открой окно."),
    ("Ей больше нет Джавис, что мы обсуждали?", "Javis, что мы обсуждали?", "Джарвис, что мы обсуждали?"),
    ("Он сказал, Джарвис, открой окно.", "Открой окно.", None),
    ("Он сказал, Джарвис, открой окно.", "Джарвис.", None),
    ("Он сказал Джарвис.", None, None),
    ("Он сказал джар вис.", None, None),
])
def test_overlapping_call_requires_an_independent_opening_name(original, redecoded, expected):
    listener = object.__new__(live_signal.Listener)
    listener.echo = None
    listener.profile = None
    locator = Mock(spec=IWakeLocator)
    locator.threshold = .43
    locator.match = WakeMatch(.96, .43, 3200)
    listener.asr = Mock()
    listener.asr.finish.return_value = redecoded
    samples = np.full(36000, .1, np.float32)
    audio, text, call, _ = listener._address(samples, original, locator)
    assert call == expected
    assert listener.asr.start.call_count == int(redecoded is not None)
    if expected:
        assert text == redecoded and len(audio) < len(samples)
    else:
        assert text == original and audio is samples


@pytest.mark.parametrize("score,second,expected", [
    (.98, "Джарвис, на связи?", "Джарвис, на связи?"),
    (.98, "", None),
    (.15, "На связи?", None),
])
def test_empty_asr_retries_only_with_a_strong_acoustic_hit(score, second, expected):
    listener = object.__new__(live_signal.Listener)
    listener.echo = None
    listener.profile = None
    locator = Mock(spec=IWakeLocator)
    locator.threshold = .43
    locator.match = WakeMatch(score, .05)
    listener.asr = Mock()
    listener.asr.finish.return_value = second
    samples = np.full(16000, .1, np.float32)
    _, _, call, _ = listener._address(samples, "", locator)
    assert call == expected
    assert listener.asr.start.call_count == int(score >= .43)


@pytest.mark.parametrize("levels,gain,expected", [
    ([.45, .51, .40, .30, .28, .32], 1200, [True]),
    ([.29, .29, .17, .08, .10, .09], 1200, [True]),
    ([.29, .29, .17, .08, .10, .09], 150, []),
    ([.02] * 6, 1200, []),
])
def test_short_raspy_call_after_echo_cancellation(monkeypatch, levels, gain, expected):
    class Echo:
        def apply(self, pcm):
            return np.frombuffer(pcm, "<i2") / 32768., -24

        def close(self):
            pass

    monkeypatch.setattr(live_signal, "Echo", Echo)
    probabilities = iter(levels + [0.] * 25)
    monkeypatch.setattr(live_signal, "VoiceActivity", lambda: lambda _: next(probabilities))
    asr = Mock()
    asr.finish.return_value = "Джарвис"
    listener = live_signal.Listener(None, "dialogue", True, lambda: asr, wake_factory=Locator)
    try:
        events = listener.feed(np.full(6 * 512, gain, dtype="<i2").tobytes())
        events += listener.feed(bytes(25 * 512 * 2))
        assert [e["wake"] for e in events if e["type"] == "result"] == expected
    finally:
        listener.close()


def test_acoustic_cutoff_tracks_dynamic_range_not_gain():
    model = object.__new__(MicroWakeDetector)
    model.threshold = .55
    model.quiet_threshold = .18
    model.aec_quiet_threshold = .05
    speech = np.repeat(np.array([.002, .14, .08], np.float32), 4000)
    assert model._cutoff(speech) == model._cutoff(.25 * speech) == .18
    assert model._cutoff(speech, echo_cancelled=True) == .05
    assert model._cutoff(speech + .05, echo_cancelled=True) == .55
    assert model._cutoff(speech + .05) == .55
    assert model._cutoff(np.zeros_like(speech)) == .55


def test_weak_peak_late_in_an_ordinary_question_cannot_restart_a_dialogue():
    model = object.__new__(MicroWakeDetector)
    model.window = 10
    model.threshold = .43
    scores = np.zeros(106)
    scores[96:] = .21
    assert not model._match(scores, .095).detected
    assert model._match(np.roll(scores, -40), .095).detected
    assert model._match(scores * 3, .095).detected


@pytest.mark.parametrize("text", ["Стоп", "Джарус, стоп!", "Стоп-стоп", "STOP", "Замолчи.", "Хватит", "Отмена"])
def test_standalone_interrupt(text):
    assert live_signal.is_interruption(text)


@pytest.mark.parametrize("text", ["", "Сто.", "Сток", "Стопка", "Не останавливай", "Стоп, проверь ещё раз"])
def test_dont_interrupt_on_substrings_or_requests(text):
    assert not live_signal.is_interruption(text)


@pytest.mark.parametrize("retry,accepted", [("Стоп.", True), ("Скажи стоп.", False)])
def test_echo_retry_requires_a_standalone_command(monkeypatch, retry, accepted):
    listener = object.__new__(Listener)
    original = np.ones(16000, dtype=np.float32)
    isolated = original[:8000]
    isolate = Mock(return_value=isolated)
    monkeypatch.setattr(live_signal, "_isolate_command", isolate)
    listener._transcribe_foreground = Mock(return_value=retry)
    stop = listener._interruption(original, "Сколько сейчас времени?", b"stereo")
    assert (stop is not None) == accepted
    isolate.assert_called_once_with(b"stereo", len(original))
    listener._transcribe_foreground.assert_called_once_with(isolated)
    assert listener._interruption(original, "Джарвис, скажи стоп", b"stereo") is None
    assert listener._interruption(original, "Скажи стоп", b"") is None
    isolate.assert_called_once()


@pytest.mark.parametrize("second,accepted", [("Стоп.", True), ("Сток.", False)])
def test_short_ambiguous_decoding_requires_confirmation(second, accepted):
    listener = object.__new__(Listener)
    listener._transcribe_foreground = Mock(return_value=second)
    audio = np.zeros(11000, dtype=np.float32)
    stop = listener._interruption(audio, "Сток.", b"")
    assert (stop is not None) == accepted
    assert len(listener._transcribe_foreground.call_args.args[0]) < len(audio)


def test_pause_after_a_name_does_not_cut_off_the_request(listener):
    listener.asr.push.return_value = "Джарвис"
    listener.asr.finish.return_value = "Джарвис, проверь связь."
    meter, = listener.feed(b"\x00\x10" * FRAME * 10 + bytes(10 * FRAME * 2), interrupt_id="answer")
    assert meter["speech"] and not meter["text"]
    event, _ = listener.feed(b"\x00\x10" * FRAME * 15 + bytes(22 * FRAME * 2), interrupt_id="answer")
    assert event["text"] == "Джарвис, проверь связь."
    assert "_interrupt_id" not in event


def test_rejected_speaker_cannot_interrupt_or_start_transcription(monkeypatch):
    monkeypatch.setattr(live_signal, "VoiceActivity", lambda: lambda x: float(x[0] != 0))
    asr = Mock()
    speaker = Mock()
    speaker.verify_wake.return_value = {"matched": False}
    listener = Listener(speaker, "dialogue", False, lambda: asr, wake_factory=Locator)
    try:
        meter, = listener.feed(b"\x00\x10" * FRAME * 9 + bytes(21 * FRAME * 2), interrupt_id="active")
        assert meter["type"] == "meter" and not meter["text"]
        speaker.verify_wake.assert_called_once()
        assert not asr.mock_calls
    finally:
        listener.close()
