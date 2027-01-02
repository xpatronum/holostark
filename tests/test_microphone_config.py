"""Offline checks for explicitly configured microphone services and plugins."""

import json
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from holostark.stt import IRecognitionProvider, IWakeDetector
from src.asr import http
from src.holostark import features
from src.holostark.app import create_app
from src.holostark.config import ConsoleConfig, load_config
from src.holostark.registry import build_registry


STT = {"provider": "openai_compatible", "base_url": "https://private.invalid/v1/", "model": "private-model"}
WAKE = {"provider": "http", "base_url": "https://private.invalid/detect/"}


@pytest.fixture(autouse=True)
def microphone_packages(voice_packages):
    voice_packages("mic")


@pytest.fixture
def console(tmp_path):
    def open_console(settings, registry=None):
        app = create_app(console_config=settings, providers=registry, native=False,
                         profile_path=tmp_path / "profile.json")
        return TestClient(app, base_url="http://127.0.0.1:8097")

    return open_console


def status(client):
    response = client.get("/api/status")
    assert response.status_code == 200
    return response.json()


def assert_text_mode(client):
    info = status(client)
    assert info["microphone"] is False
    assert info["profile"] is None
    assert all(info["providers"][kind] == {} for kind in ("asr", "wake", "speaker"))
    assert info["default_asr"] is None
    assert info["providers"]["text"]
    assert client.app.state.executor is None


@pytest.mark.parametrize("packages", [(), ("mic",), ("mic", "capture")])
def test_packages_never_register_or_scan_for_models(monkeypatch, voice_packages, packages):
    voice_packages(*packages)
    probe = Mock(wraps=features.find_spec)
    monkeypatch.setattr(features, "find_spec", probe)
    catalog = build_registry(ConsoleConfig()).describe()
    assert catalog["asr"] == catalog["wake"] == catalog["speaker"] == {}
    probe.assert_not_called()


def test_private_endpoints_resolve_env_keys_and_create_clients_lazily(tmp_path, monkeypatch, console):
    monkeypatch.setenv("TEST_STT_KEY", "stt-secret")
    monkeypatch.setenv("TEST_WAKE_KEY", "wake-secret")
    path = tmp_path / "console.yaml"
    path.write_text("""
voice:
  stt:
    provider: openai_compatible
    label: Transcriber
    base_url: https://private.invalid/v1/
    model: private-model
    language: ru
    api_key: ${TEST_STT_KEY}
  wakeword:
    provider: http
    base_url: https://private.invalid/detect/
    api_key: ${TEST_WAKE_KEY}
""")
    settings = load_config(path)
    transcriber = Mock(return_value=Mock(spec=IRecognitionProvider))
    detector = Mock(return_value=Mock(spec=IWakeDetector))
    monkeypatch.setattr(http, "TranscriptionClient", transcriber)
    monkeypatch.setattr(http, "WakeClient", detector)
    registry = build_registry(settings)
    with console(settings, registry) as client:
        info = status(client)
        assert info["providers"]["asr"] == {"stt": "Transcriber"}
        assert info["providers"]["wake"] == {"http": "HTTP"}
        assert info["default_asr"] == "stt"
        for secret in ("stt-secret", "wake-secret"):
            assert secret not in repr(settings) + settings.model_dump_json()
        for hidden in ("private.invalid", "private-model", "stt-secret", "wake-secret"):
            assert hidden not in repr(info) + repr(registry.describe())
        transcriber.assert_not_called()
        detector.assert_not_called()
        assert registry.create("asr") is transcriber.return_value
        transcriber.assert_called_once_with(base_url="https://private.invalid/v1", model="private-model",
                                             language="ru", api_key="stt-secret")
        detector.assert_not_called()
        assert client.app.state.wake_factory() is detector.return_value
        detector.assert_called_once_with(base_url=WAKE["base_url"], api_key="wake-secret")


@pytest.mark.parametrize("key,endpoint", [("stt", STT), ("wakeword", WAKE)])
@pytest.mark.parametrize("overrides", [
    {"provider": "unknown"}, {"base_url": "file:///private-value"},
    {"base_url": "http://user:private-value@invalid.test"},
    {"base_url": "https://invalid.test/path?secret=private-value"},
    {"base_url": "https://invalid.test/#private-value"},
    {"api_key": "private-value"}, {"api_key": "${ABSENT_TEST_KEY}"},
])
def test_bad_service_settings_rejected_without_leaking_values(tmp_path, monkeypatch, key, endpoint, overrides):
    monkeypatch.delenv("ABSENT_TEST_KEY", raising=False)
    path = tmp_path / "console.yaml"
    path.write_text(json.dumps({"voice": {key: endpoint | overrides}}))
    with pytest.raises(ValueError, match=rf"voice\.{key}") as exc:
        load_config(path)
    assert "private-value" not in str(exc.value)


@pytest.mark.parametrize("bad", [
    {"voice": {"stt": {"provider": "openai_compatible", "base_url": STT["base_url"]}}},
    {"voice": {"stt": STT | {"model": "  "}}},
    {"voice": {"stt": STT | {"language": "a" * 33}}},
    {"voice": {"wake_name": " ! "}}, {"voice": {"wakeword": "../path"}},
    {"voice": {"speaker": "module:factory"}}, {"voice": {"speaker": True}},
    {"microphone": {"enabled": "yes"}}, {"microphone": {"minimum_db": -81}},
    {"microphone": {"minimum_db": -9}}, {"microphone": {"minimum_db": float("nan")}},
])
def test_strict_microphone_settings(bad):
    with pytest.raises(ValueError):
        ConsoleConfig.model_validate(bad)


@pytest.mark.parametrize("options,activation,name", [
    ({}, "manual", None),
    ({"wake_name": "  Алиса "}, "name", "Алиса"),
    ({"wakeword": WAKE}, "wake", None),
    ({"wakeword": WAKE, "wake_name": "Алиса"}, "wake", "Алиса"),
])
def test_activation_without_speaker_verification(console, options, activation, name):
    settings = ConsoleConfig(voice={"stt": STT, **options})
    with console(settings) as client:
        info = status(client)
        assert info["microphone"] is True
        assert info["profile"] is None
        assert info["activation"] == activation
        assert info["wake_name"] == name
        assert info["follow_up_seconds"] == (0 if activation == "manual" else settings.voice.follow_up_seconds)
        assert (client.app.state.wake_factory is not None) == (activation == "wake")


@pytest.mark.parametrize("reason", ["disabled", "env", "missing-packages", "no-asr", "missing-wake", "missing-speaker"])
def test_unavailable_microphone_or_selected_plugin_fails_closed(console, monkeypatch, voice_packages, reason):
    if reason == "env":
        monkeypatch.setenv("HOLOSTARK_MIC", "off")
    if reason == "missing-packages":
        voice_packages()
    settings = ConsoleConfig(
        microphone={"enabled": reason != "disabled"},
        voice={"stt": None if reason == "no-asr" else STT,
               "wakeword": "missing" if reason == "missing-wake" else WAKE,
               "speaker": "missing" if reason == "missing-speaker" else None},
    )
    registry = build_registry(settings)
    unrelated = Mock(side_effect=AssertionError("unexpected fallback"))
    registry.add("wake", "other", "Other detector", unrelated)
    registry.add("speaker", "other", "Other encoder", unrelated)
    with console(settings, registry) as client:
        assert_text_mode(client)
    unrelated.assert_not_called()


def test_speaker_startup_error_is_private_and_never_skips_verification(console, caplog):
    settings = ConsoleConfig(voice={"stt": STT, "speaker": "owner"})
    registry = build_registry(settings)
    broken = Mock(side_effect=RuntimeError("private-key"))
    registry.add("speaker", "owner", "Selected encoder", broken)
    with console(settings, registry) as client:
        assert_text_mode(client)
        assert "private-key" not in repr(status(client))
    broken.assert_called_once_with()
    assert "private-key" not in caplog.text


def test_unselected_plugins_cannot_enable_detection_or_verification(console):
    settings = ConsoleConfig(voice={"stt": STT})
    registry = build_registry(settings)
    unused = Mock(side_effect=AssertionError("unexpected activation"))
    registry.add("wake", "other", "Other detector", unused)
    registry.add("speaker", "other", "Other encoder", unused)
    with console(settings, registry) as client:
        info = status(client)
        assert info["microphone"] is True and info["profile"] is None
        assert info["activation"] == "manual" and info["wake_name"] is None
        assert client.app.state.wake_factory is None
    unused.assert_not_called()


def test_selected_plugins_override_registration_order(console):
    class Encoder:
        encoder_id = "test-space-v2"
        dimensions = 7

        def __call__(self, samples):
            pytest.fail("status page must not process audio")

    settings = ConsoleConfig(voice={"stt": STT, "wakeword": "selected", "speaker": "owner",
                                    "long_threshold": 0.41})
    registry = build_registry(settings)
    unrelated = Mock(side_effect=AssertionError("wrong plugin"))
    speaker = Mock(return_value=Encoder())
    wake = Mock(return_value=Mock(spec=IWakeDetector))
    registry.add("wake", "first", "First detector", unrelated)
    registry.add("speaker", "first", "First encoder", unrelated)
    registry.add("wake", "selected", "Selected detector", wake)
    registry.add("speaker", "owner", "Selected encoder", speaker)
    with console(settings, registry) as client:
        info = status(client)
        assert info["microphone"] is True and info["activation"] == "wake"
        assert info["profile"]["ready"] is False
        assert info["profile"]["threshold"] == 0.41
        speaker.assert_called_once_with()
        wake.assert_not_called()
        assert client.app.state.wake_factory() is wake.return_value
        wake.assert_called_once_with()
    unrelated.assert_not_called()
