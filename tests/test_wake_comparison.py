"""One PCM source, two independent detectors and no assistant requests."""
import re
from unittest.mock import Mock

import numpy as np
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from src.asr.mask import Detection, IWakeDetector
from src.holostark import comparison, config
from src.holostark.app import create_app
from src.holostark.launcher import models
from src.holostark.registry import Registry, build_registry

URL = "http://127.0.0.1:8097"
WS = "ws://127.0.0.1:8097/compare-wake"


class Detector(IWakeDetector):
    def __init__(self, hit):
        self.hit = hit
        self.closed = False
        self.samples = []

    def reset(self):
        self.samples.clear()

    def push(self, samples):
        self.samples.extend(samples)
        return []

    def finish(self):
        return [Detection(len(self.samples), .8)] if self.hit else []

    def close(self):
        self.closed = True


@pytest.fixture
def trial(tmp_path, monkeypatch):
    cfg = tmp_path / "console.yaml"
    cfg.write_text("speaker_verification: false\nvoice: {follow_up_seconds: 15}\n")
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(cfg))
    monkeypatch.setenv("HOLOSTARK_MIC", "on")
    monkeypatch.setattr(comparison, "VoiceActivity", lambda: lambda x: float(x[0] != 0))
    registry = Registry()
    a, b = Detector(True), Detector(False)
    registry.add("wake", "first", "First", lambda: a)
    registry.add("wake", "second", "Second", lambda: b)
    profile = Mock(side_effect=AssertionError("profile should not be loaded"))
    app = create_app(native=False, providers=registry, profile_factory=profile)
    with TestClient(app, base_url=URL) as client:
        token = re.search('name="voice-token" content="([^"]+)', client.get("/").text)[1]
        yield client, dict(token=token, source="browser"), a, b
    profile.assert_not_called()


def test_same_audio_one_decision_each_and_no_profile_or_transcript(trial):
    client, hello, a, b = trial
    status = client.get("/api/status").json()
    assert status["wake_detectors"] == {"first": "First", "second": "Second"}
    assert status["default_wake"] == "first"
    assert status["microphone"] and not status["speaker_verification"]
    assert status["profile"] is None and status["follow_up_seconds"] == 15
    with client.websocket_connect(WS, headers={"origin": URL}) as ws:
        ws.send_json(hello)
        assert ws.receive_json()["type"] == "listening"
        assert client.get("/api/status").json()["busy"]
        pcm = (np.ones(512 * 9, dtype="<i2") * 1600).tobytes()
        for block in (pcm[:102], pcm[102:], bytes(512 * 2 * 10)):
            ws.send_bytes(block)
            assert set(ws.receive_json()) == {"type", "speech", "db"}
        ws.send_bytes(bytes(512 * 2 * 10))
        event = ws.receive_json()
        assert set(event) == {"type", "seconds", "hits"}
        assert event["type"] == "comparison"
        assert event["hits"] == {"first": True, "second": False}
    assert a.closed and b.closed
    assert a.samples == b.samples and len(a.samples) == 512 * 27
    assert not client.get("/api/status").json()["busy"]


def test_comparison_rejects_bad_token_and_does_not_preempt_active_mic(trial):
    client, hello, a, b = trial
    with client.websocket_connect(WS, headers={"origin": URL}) as ws:
        ws.send_json(dict(hello, token="wrong"))
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    with client.websocket_connect(WS, headers={"origin": URL}) as active:
        active.send_json(hello)
        assert active.receive_json()["type"] == "listening"
        with client.websocket_connect(WS, headers={"origin": URL}) as other:
            other.send_json(hello)
            assert other.receive_json()["type"] == "error"
        assert not a.closed and not b.closed
        active.send_text("stop")
        with pytest.raises(WebSocketDisconnect):
            active.receive_json()
    assert a.closed and b.closed


def test_comparison_silence_timeout_is_not_a_miss(trial, monkeypatch):
    client, hello, a, b = trial
    monkeypatch.setattr(comparison, "TRIAL_SECONDS", 1)
    with client.websocket_connect(WS, headers={"origin": URL}) as ws:
        ws.send_json(hello)
        assert ws.receive_json()["type"] == "listening"
        for _ in range(2):
            ws.send_bytes(bytes(16000))
            assert ws.receive_json()["type"] == "meter"
        ws.send_bytes(bytes(512))
        assert ws.receive_json()["type"] == "error"
    assert a.closed and b.closed


def test_legacy_config_and_optional_local_model(tmp_path, monkeypatch):
    monkeypatch.delenv("HOLOSTARK_CONFIG", raising=False)
    monkeypatch.delenv("HOLOSTARK_PLUGINS", raising=False)
    monkeypatch.setenv("HOLOSTARK_MIC", "on")
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setattr(models, "ROOT", tmp_path)
    folder = tmp_path / "configs"
    folder.mkdir()
    (folder / "local.yaml").write_text("speaker_verification: false\nfollow_up_seconds: 15\n")
    old = config.load_config()
    assert not old.speaker_verification and old.voice.follow_up_seconds == 15
    path = folder / "console.local.yaml"
    path.write_text("microphone:\n  micro_wake_word: {model: ./local.tflite}\n  default_wake: micro-wake-word\n")
    model = models.JarvisModel().path
    model.parent.mkdir(parents=True)
    model.touch()
    cfg = config.load_config()
    assert cfg.speaker_verification
    with pytest.raises(ValueError, match="micro_wake_word.model"):
        build_registry(cfg)
    (folder / "local.tflite").touch()
    assert list(build_registry(cfg).describe()["wake"]) == ["micro-wake-word", "jarvis-v2"]
    path.write_text("follow_up_seconds: 15\nvoice: {follow_up_seconds: 10}")
    with pytest.raises(ValueError, match="once"):
        config.load_config()


def test_follow_ups_for_unverified_voices_require_explicit_duration():
    assert config.ConsoleConfig(speaker_verification=False).voice.follow_up_seconds == 0
    assert config.ConsoleConfig().voice.follow_up_seconds == 180
