import json
import os
import stat

import numpy as np
import pytest
import soundfile as sf

from src.asr import voice_profile as vp


def phrase(freq=180, seconds=3):
    t = np.arange(round(seconds * vp.RATE)) / vp.RATE
    y = (0.075 + 0.06 * np.sin(2 * np.pi * 4 * t)) * np.sin(2 * np.pi * freq * t)
    return y.astype(np.float32)


class TestEncoder:
    """Synthetic frequencies below 300 Hz represent one speaker, above 300 another."""

    def __call__(self, x):
        assert x.ndim == 1 and x.dtype == np.float32
        rate = vp.RATE
        freq = round(np.argmax(np.abs(np.fft.rfft(x))) * rate / len(x))
        angle = (freq - 180) * 0.01 if freq < 300 else np.pi / 2
        vec = np.zeros(256, dtype=np.float32)
        vec[:2] = np.cos(angle), np.sin(angle)
        return vec


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setattr(vp, "SpeakerEncoder", lambda _: TestEncoder())
    return vp.VoiceProfile(tmp_path / "voice" / "state.json")


@pytest.fixture
def ready(profile):
    for freq in (180, 200, 220):
        profile.enroll(phrase(freq))
    return profile


def test_private_profile_roundtrip_and_reset(ready):
    p = ready
    assert isinstance(p, vp.ISpeakerProfile)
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
    restored = vp.VoiceProfile(p.path)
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


def test_local_wespeaker_cross_scene_and_negative_controls(tmp_path):
    root = vp.MODEL.parents[2]
    corpus = root / "data/jarvis_ru/corpus_v1/audio"
    probe = root / "outputs/speaker_probe/audio"
    refs = [corpus / f"{n:04}.wav" for n in (11, 12, 15, 24)]
    cases = [(probe / f"{i}-{kind}.wav", kind == "aec")
             for i in range(8) for kind in ("aec", "otherAEC", "bgAEC")]
    if not all(path.exists() for path in [vp.MODEL, *refs, *(path for path, _ in cases)]):
        pytest.skip("Optional local WeSpeaker model and voice probe corpus")
    pytest.importorskip("onnxruntime")
    pytest.importorskip("torchaudio")
    resample_poly = pytest.importorskip("scipy.signal").resample_poly

    def load(path):
        x, rate = sf.read(path, dtype="float32")
        return resample_poly(x, vp.RATE, rate)

    p = vp.VoiceProfile(tmp_path / "test-profile.json")
    for path in refs:
        p.enroll(load(path))
    for path, expected in cases:
        assert p.verify(load(path))["matched"] is expected, path.name


def test_reject_conflicting_vectors_when_reloading(ready):
    state = json.loads(ready.path.read_text())
    state["vectors"][1] = [-v for v in state["vectors"][0]]
    ready.path.write_text(json.dumps(state))
    with pytest.raises(ValueError, match="Повреждён"):
        vp.VoiceProfile(ready.path)


def test_dialogue_calibration_is_runtime_only(ready):
    policy = vp.VoicePolicy()
    data = ready.path.read_bytes()
    profile = vp.VoiceProfile(ready.path, policy=policy)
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
    from src.holostark.config import ConsoleConfig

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
    ready._encoder = lambda samples: vector
    brief = phrase(200, 0.55)
    match = ready.verify_wake(brief)
    assert match["matched"] and match["name_only"]
    assert not ready.verify_wake(phrase(200, 2))["matched"]
    ready.set_threshold(0.50)
    assert not ready.verify_wake(brief)["matched"]
