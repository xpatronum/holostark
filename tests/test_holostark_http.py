"""Exercise external speech through the same YAML and console paths as a real launch."""
import re
import sys
import types

from fastapi.testclient import TestClient
import httpx
import pytest
import yaml

from src.holostark.app import create_app
from src.holostark.config import load_config
from src.holostark.registry import build_registry

URL = "http://127.0.0.1:8097"
SETTINGS = dict(provider="openai_compatible", base_url="https://tts.example.invalid/api/v1/",
                voice="speaker-id", model="selected", sample_rate=24000, label="My voice")


def config(tmp_path, **options):
    path = tmp_path / "voice.yaml"
    path.write_text(yaml.safe_dump({"voice": {"tts": SETTINGS | options}}))
    return load_config(path)


@pytest.mark.parametrize("provider", ["openai_compatible", "elevenlabs"])
def test_only_the_selected_provider_receives_a_request(tmp_path, monkeypatch, voice_packages, provider):
    voice_packages()
    monkeypatch.setenv("SYNTH_TOKEN", "private-key")
    cfg = config(tmp_path, provider=provider, api_key="${SYNTH_TOKEN}")
    client = httpx.AsyncClient
    requests = []

    def serve(request):
        requests.append(request)
        return httpx.Response(200, headers={"Content-Type": "audio/pcm"}, content=bytes(256))

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(**dict(kw, transport=httpx.MockTransport(serve))))
    with TestClient(create_app(console_config=cfg), base_url=URL) as browser:
        status = browser.get("/api/status")
        assert status.json()["providers"]["speech"] == {"tts": "My voice"}
        assert status.json()["default_speech"] == "tts"
        assert not any(v in status.text for v in ("private-key", "example.invalid", "speaker-id"))
        assert not requests
        token = re.search('name="voice-token" content="([^"]+)', browser.get("/").text)[1]
        assert browser.post("/api/warmup?speech=tts", headers={"X-Voice-Token": token}).is_success
        assert len(requests) == 1
        request = requests[0]
        if provider == "openai_compatible":
            assert request.url.path == "/api/v1/audio/speech"
            assert request.headers["authorization"] == "Bearer private-key"
        else:
            assert request.url.path == "/api/v1/text-to-speech/speaker-id/stream"
            assert request.headers["xi-api-key"] == "private-key"


@pytest.mark.parametrize("bad", [
    {"provider": "unknown"}, {"api_key": "private-key"}, {"api_key": "${ABSENT_TOKEN}"},
    {"base_url": "https://private-key@host/path"}, {"base_url": "http://host/?key=private-key"},
    {"provider": "elevenlabs", "voice": "../other"}, {"provider": "elevenlabs", "stream_format": "sse"},
    {"provider": "elevenlabs", "sample_rate": 96000}, {"sample_rate": True}, {"sample_rate": 0},
    {"label": " "}, {"model": ""}, {"voice": ""}, {"stream_format": "mp3"},
])
def test_bad_options_fail_at_load_without_disclosing_secrets(tmp_path, monkeypatch, bad):
    monkeypatch.delenv("ABSENT_TOKEN", raising=False)
    with pytest.raises(ValueError) as error:
        config(tmp_path, **bad)
    assert "voice.tts" in str(error.value)
    assert "private-key" not in str(error.value)


def test_plugin_registration_is_lazy_even_with_native_capture(monkeypatch, voice_packages):
    voice_packages()
    created = []

    def register(registry):
        registry.add("speech", "test", "Plugin", lambda: created.append(True))

    monkeypatch.setitem(sys.modules, "test_tts", types.SimpleNamespace(register=register))
    monkeypatch.setenv("HOLOSTARK_PLUGINS", "test_tts")
    with TestClient(create_app(), base_url=URL) as client:
        assert client.get("/api/status").json()["default_speech"] == "test"
    assert not created


def test_endpoint_is_optional_and_independent_from_text_settings(tmp_path, voice_packages):
    voice_packages()
    cfg = config(tmp_path, stream_format="sse", sample_rate=44100)
    speech = build_registry(cfg).create("speech")
    assert speech.sample_rate == 44100
    assert cfg.llm is None
    assert not build_registry().describe()["speech"]
