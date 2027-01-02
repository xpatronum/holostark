import json
import os
import stat

import numpy as np
import pytest

from holostark.stt import ISpeakerEncoder, ISpeakerProfile, speaker_profile
from holostark.asr import voice_profile as vp


def phrase(freq=180, seconds=3):
    t = np.arange(round(seconds * vp.RATE)) / vp.RATE
    y = (0.075 + 0.06 * np.sin(2 * np.pi * 4 * t)) * np.sin(2 * np.pi * freq * t)
    return y.astype(np.float32)


class SyntheticEncoder:
    """Synthetic frequencies below 300 Hz represent one speaker, above 300 another."""

    encoder_id = "synthetic-v1"
    dimensions = 4

    def __call__(self, x):
        assert x.ndim == 1 and x.dtype == np.float32
        rate = vp.RATE
        freq = round(np.argmax(np.abs(np.fft.rfft(x))) * rate / len(x))
        angle = (freq - 180) * 0.01 if freq < 300 else np.pi / 2
        vec = np.zeros(self.dimensions, dtype=np.float32)
        vec[:2] = np.cos(angle), np.sin(angle)
        return vec


@pytest.fixture
def profile(tmp_path):
    encoder = SyntheticEncoder()
    assert isinstance(encoder, ISpeakerEncoder)
    return speaker_profile(tmp_path / "voice" / "state.json", encoder=encoder)


@pytest.fixture
def ready(profile):
    for freq in (180, 200, 220):
        profile.enroll(phrase(freq))
    return profile


def test_private_profile_roundtrip_and_reset(ready):
    p = ready
    assert isinstance(p, ISpeakerProfile)
    assert p.status()["count"] == 3 and p.status()["ready"]
    if os.name == "posix":
        assert stat.S_IMODE(p.path.stat().st_mode) == 0o600
    assert set(json.loads(p.path.read_text())) == {"vectors", "threshold", "encoder"}
    auto = p.status()["auto_threshold"]
    assert 0.35 <= auto <= 0.52
    before = p.path.read_bytes()
    assert p.preview(phrase(190)) > 0.9
    assert p.verify(phrase(190))["matched"]
    assert not p.verify(phrase(400))["matched"]
    assert p.path.read_bytes() == before
    assert p.set_threshold(0.65)["manual"]
    restored = speaker_profile(p.path, encoder=SyntheticEncoder())
    assert restored.status()["threshold"] == 0.65
    assert restored.set_threshold(None)["threshold"] == auto
    assert not restored.reset()["ready"]
    assert not p.path.exists()
    assert restored.preview(phrase()) is None
    assert not restored.verify(phrase())["matched"]


def test_ambiguous_enrollment_never_overwrites_state(profile):
    assert not profile.enroll(phrase())["ready"]
    before = profile.path.read_bytes()
    for signal in [phrase(), phrase(400), np.concatenate([phrase(180), phrase(400)])]:
        with pytest.raises(ValueError):
            profile.enroll(signal)
        assert profile.path.read_bytes() == before
    assert profile.status()["count"] == 1


def test_speaker_change_rejected_even_with_strong_full_score(ready):
    sample = np.concatenate([phrase(200, 5), phrase(400, 2)])
    check = ready.verify(sample)
    assert check["score"] > check["threshold"]
    assert not check["matched"] and "Часть" in check["reason"]


@pytest.mark.parametrize("threshold", [0.19, 0.91, float("nan"), True, "0.5"])
def test_invalid_threshold(profile, threshold):
    with pytest.raises(ValueError):
        profile.set_threshold(threshold)
    assert not profile.path.exists()


def test_bad_input_and_silence(ready):
    noise = np.random.default_rng(42).normal(0, 0.02, vp.RATE * 3)
    for signal in [np.zeros(48000), np.full(48000, np.nan), np.full(48000, 0.2),
                   np.zeros((48000, 2)), phrase(seconds=0.4), phrase() / 100,
                   np.sign(phrase()), noise, np.pad(phrase(seconds=0.3), (24000, 32000))]:
        assert not ready.verify(signal)["matched"]
        with pytest.raises(ValueError):
            ready.enroll(signal)
    assert ready.preview(np.zeros(18000)) is None


def test_atomic_replace_failure_preserves_previous_profile(ready, monkeypatch):
    before = ready.path.read_bytes()
    status = ready.status()

    def fail(source, target):
        raise OSError("read-only")

    monkeypatch.setattr(vp.os, "replace", fail)
    with pytest.raises(OSError):
        ready.set_threshold(0.75)
    assert ready.status() == status
    assert ready.path.read_bytes() == before
    assert list(ready.path.parent.iterdir()) == [ready.path]


@pytest.mark.parametrize("field,value", [
    ("encoder_id", ""), ("encoder_id", "  "), ("encoder_id", None),
    ("dimensions", 0), ("dimensions", -1), ("dimensions", True), ("dimensions", 4.0),
])
def test_invalid_encoder_metadata(tmp_path, field, value):
    encoder = SyntheticEncoder()
    setattr(encoder, field, value)
    with pytest.raises(ValueError, match=field):
        speaker_profile(tmp_path / "profile.json", encoder=encoder)


@pytest.mark.parametrize("field,value", [("encoder_id", "other-space"), ("dimensions", 7)])
def test_incompatible_encoder_cannot_use_enrollment(ready, field, value):
    previous = ready.path.read_bytes()
    encoder = SyntheticEncoder()
    setattr(encoder, field, value)
    with pytest.raises(ValueError, match="Повреждён"):
        speaker_profile(ready.path, encoder=encoder)
    assert ready.path.read_bytes() == previous


@pytest.mark.parametrize("output", [
    np.ones(1), np.eye(4)[:1], np.zeros(4), np.full(4, np.nan), np.full(4, np.inf),
    np.ones(4), np.full(4, 1e250), ["1", "0", "0", "0"], None,
])
def test_invalid_embedding_cannot_enroll_or_match(ready, output):
    class BrokenEncoder(SyntheticEncoder):
        def __call__(self, samples):
            return output

    before = ready.path.read_bytes()
    profile = speaker_profile(ready.path, encoder=BrokenEncoder())
    with pytest.raises(ValueError, match="кодировщика"):
        profile.enroll(phrase(240))
    assert profile.preview(phrase()) is None
    assert not profile.verify(phrase())["matched"]
    assert not profile.verify_follow_up(phrase())["matched"]
    assert not profile.verify_wake(phrase(200, 0.55))["matched"]
    assert ready.path.read_bytes() == before


def test_plugin_preprocessing_cannot_erase_a_speaker_change(ready):
    class PreprocessingEncoder(SyntheticEncoder):
        def __call__(self, samples):
            result = super().__call__(samples)
            samples[:] = 0
            return result

    profile = speaker_profile(ready.path, encoder=PreprocessingEncoder())
    sample = np.concatenate([phrase(200, 5), phrase(400, 2)])
    original = sample.copy()
    assert not profile.verify(sample)["matched"]
    np.testing.assert_array_equal(sample, original)


def test_window_encoder_failure_rejects_strong_match(ready):
    class UnavailableEncoder(SyntheticEncoder):
        def __call__(self, samples):
            if len(samples) < 2 * vp.RATE:
                raise RuntimeError("private endpoint details")
            return super().__call__(samples)

    before = ready.path.read_bytes()
    profile = speaker_profile(ready.path, encoder=UnavailableEncoder())
    check = profile.verify(phrase(200))
    assert not check["matched"] and check["score"] is None
    assert "private" not in check["reason"]
    with pytest.raises(ValueError, match="кодировщика"):
        profile.enroll(phrase(240))
    assert ready.path.read_bytes() == before


def test_encoder_identity_cannot_change_after_open(ready):
    encoder = SyntheticEncoder()
    profile = speaker_profile(ready.path, encoder=encoder)
    assert profile.verify(phrase())["matched"]
    encoder.encoder_id = "synthetic-v2"
    assert not profile.verify(phrase())["matched"]


def test_reused_embedding_buffer_preserves_distinct_windows(tmp_path):
    class ReusingEncoder(SyntheticEncoder):
        buffer = np.empty(SyntheticEncoder.dimensions, dtype=np.float32)

        def __call__(self, samples):
            self.buffer[:] = super().__call__(samples)
            return self.buffer

    profile = speaker_profile(tmp_path / "profile.json", encoder=ReusingEncoder())
    with pytest.raises(ValueError, match="внутри"):
        profile.enroll(np.concatenate([phrase(180), phrase(400)]))
    assert not profile.status()["count"]


def test_reject_conflicting_vectors_when_reloading(ready):
    state = json.loads(ready.path.read_text())
    state["vectors"][1] = [-v for v in state["vectors"][0]]
    ready.path.write_text(json.dumps(state))
    with pytest.raises(ValueError, match="Повреждён"):
        speaker_profile(ready.path, encoder=SyntheticEncoder())


def test_dialogue_calibration_is_runtime_only(ready):
    policy = vp.VoicePolicy()
    data = ready.path.read_bytes()
    profile = speaker_profile(ready.path, encoder=SyntheticEncoder(), policy=policy)
    assert profile.status()["threshold"] == .37
    for duration, wake, follow in ((.45, .22, .2), (.75, .27, .25), (1.25, .32, .3), (3, .37, .35)):
        clip = phrase(195, duration)
        assert profile.verify(clip)["matched"]
        assert profile.verify(clip)["threshold"] == wake
        assert profile.verify_follow_up(clip)["threshold"] == follow
        assert not profile.verify_follow_up(phrase(400, duration))["matched"]
    assert ready.path.read_bytes() == data
    mixed = np.concatenate([phrase(195, 4), phrase(400, 2)])
    assert not profile.verify_follow_up(mixed)["matched"]
    assert not profile.verify_follow_up(phrase(195, .18))["matched"]
    assert not profile.verify_follow_up(np.zeros(16000, "f"))["matched"]
    profile.set_threshold(.68)
    assert profile.verify(phrase(195, .45))["threshold"] == .68
    assert profile.verify_follow_up(phrase(195, .45))["threshold"] == .68


def test_voice_policy_is_strict_and_configurable():
    from holostark.config import ConsoleConfig

    cfg = ConsoleConfig(harness={"type": "codex"}, voice={"follow_up_seconds": 120, "long_threshold": .4})
    assert cfg.voice.follow_up_seconds == 120
    assert cfg.voice.threshold(3, follow_up=True) == .38
    for bad in ({"follow_up_seconds": -1}, {"short_threshold": .5}, {"long_threshold": float("nan")},
                {"minimum_seconds": .01}, {"follow_up_seconds": True}, {"brief_threshold": .05}):
        with pytest.raises(ValueError):
            vp.VoicePolicy(**bad)


def test_brief_acoustic_wake_still_requires_identity_and_respects_manual_threshold(ready):
    brief = phrase(200, 0.55)
    assert not ready.verify(brief)["matched"]
    assert ready.verify_wake(brief)["matched"]
    assert not ready.verify_wake(phrase(400, 0.55))["matched"]
    assert not ready.verify_wake(np.zeros(16000, np.float32))["matched"]
    ready.set_threshold(0.72)
    assert ready.verify_wake(brief)["threshold"] == 0.72


def test_marginal_match_is_limited_to_the_name(ready):
    # Simulate a speaker score between the brief and regular thresholds.
    vector = 0.45 * ready._center()
    vector[2] = np.sqrt(1 - 0.45 ** 2)

    class MarginalEncoder(SyntheticEncoder):
        def __call__(self, samples):
            return vector

    ready = speaker_profile(ready.path, encoder=MarginalEncoder())
    brief = phrase(200, 0.55)
    match = ready.verify_wake(brief)
    assert match["matched"] and match["name_only"]
    assert not ready.verify_wake(phrase(200, 2))["matched"]
    ready.set_threshold(0.50)
    assert not ready.verify_wake(brief)["matched"]
