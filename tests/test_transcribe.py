"""Synthetic PCM only. No microphones, downloaded weights or external processes."""

import sys
from types import SimpleNamespace
import wave
from unittest.mock import Mock, call

import httpx
import numpy as np
import pytest

from holostark.stt import IRecognitionProvider
from holostark.asr import transcribe
from holostark.launcher import cli


def wav(path, data, rate=16000, channels=1, width=2):
    with wave.open(str(path), "wb") as file:
        file.setparams((channels, width, rate, 0, "NONE", ""))
        file.writeframes(data)
    return path


@pytest.mark.parametrize("rate,channels", [(16000, 1), (44100, 2), (48000, 1)])
def test_mono_float_blocks_and_final_flush(tmp_path, rate, channels):
    samples = np.full((rate, channels), 16384, dtype="<i2")
    if channels == 2:
        samples[:, 1] = 0
    path = wav(tmp_path / "input.wav", samples.tobytes(), rate, channels)
    recognizer = Mock(spec=IRecognitionProvider)
    recognizer.finish.return_value = "final"
    assert transcribe.transcribe(path, lambda: recognizer) == "final"
    assert recognizer.method_calls[0] == call.start()
    assert recognizer.method_calls[-2:] == [call.finish(), call.close()]
    blocks = [c.args[0] for c in recognizer.push.call_args_list]
    assert len(blocks) > 1
    audio = np.concatenate(blocks)
    assert audio.dtype == np.float32 and audio.shape == (16000,)
    assert audio.mean() == pytest.approx(0.5 / channels, abs=1e-4)


def test_validate_before_opening_recognizer(tmp_path):
    path = tmp_path / "invalid.wav"
    factory = Mock(side_effect=AssertionError)
    path.write_bytes(b"bad")
    with pytest.raises(ValueError, match="PCM WAV"):
        transcribe.transcribe(path, factory)
    for data, channels, width in [(b"", 1, 2), (bytes(8), 1, 1), (bytes(12), 3, 2)]:
        wav(path, data, channels=channels, width=width)
        with pytest.raises(ValueError, match="PCM WAV"):
            transcribe.transcribe(path, factory)


def test_truncated_recording_closes_stream(tmp_path):
    path = wav(tmp_path / "short.wav", bytes(16000))
    path.write_bytes(path.read_bytes()[:-2])
    recognizer = Mock(spec=IRecognitionProvider)
    with pytest.raises(ValueError, match="Truncated"):
        transcribe.transcribe(path, lambda: recognizer)
    recognizer.finish.assert_not_called()
    recognizer.close.assert_called_once()


def test_cli_needs_a_recognizer_without_installing_one(tmp_path, monkeypatch, voice_packages, capsys):
    voice_packages("mic")
    path = wav(tmp_path / "test.wav", bytes(3200))
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    with pytest.raises(SystemExit) as exc:
        cli.main(["transcribe", str(path)])
    assert exc.value.code == 1
    assert "voice.stt" in capsys.readouterr().err
    assert not (tmp_path / ".models").exists()


@pytest.fixture
def recognizers(monkeypatch, voice_packages):
    voice_packages("mic")
    instances = {}
    for key in ("first", "second"):
        instance = Mock(spec=IRecognitionProvider)
        instance.finish.return_value = key
        instances[key] = instance

    def register(registry):
        for key, instance in instances.items():
            registry.add("asr", key, key, lambda obj=instance: obj)

    monkeypatch.setitem(sys.modules, "mock_asr", SimpleNamespace(register=register))
    monkeypatch.setenv("HOLOSTARK_PLUGINS", "mock_asr")
    return instances


@pytest.mark.parametrize(("selector", "expected"), [([], "first"), (["--asr", "second"], "second")])
def test_cli_selects_registered_recognizer_and_explicit_config(
        tmp_path, monkeypatch, capsys, recognizers, selector, expected):
    path = wav(tmp_path / "example.wav", bytes(8000))
    settings = tmp_path / "test.yaml"
    settings.write_text("harness: {type: codex}")
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(tmp_path / "missing.yaml"))
    assert cli.main(["transcribe", str(path), "--config", str(settings), *selector]) == 0
    assert capsys.readouterr().out == expected + "\n"
    recognizers[expected].start.assert_called_once_with()
    recognizers[expected].close.assert_called_once_with()
    for key, other in recognizers.items():
        if key != expected:
            assert not other.method_calls


def test_cli_unknown_provider_never_uses_another_one(tmp_path, capsys, recognizers):
    path = wav(tmp_path / "example.wav", bytes(8000))
    with pytest.raises(SystemExit):
        cli.main(["transcribe", str(path), "--asr", "unknown"])
    assert "Unknown --asr" in capsys.readouterr().err
    for instance in recognizers.values():
        assert not instance.method_calls


def test_cli_reports_provider_errors_without_secrets(tmp_path, capsys, recognizers):
    path = wav(tmp_path / "example.wav", bytes(8000))
    recognizers["first"].finish.side_effect = ValueError("private-value")
    with pytest.raises(SystemExit) as exc:
        cli.main(["transcribe", str(path)])
    assert exc.value.code == 1
    output = capsys.readouterr()
    assert "private-value" not in output.err and not output.out
    assert "Transcription failed" in output.err
    recognizers["first"].close.assert_called_once_with()
    assert not recognizers["second"].method_calls


def test_cli_yaml_sends_audio_only_to_configured_stt(tmp_path, monkeypatch, voice_packages, capsys):
    voice_packages("mic")
    path = wav(tmp_path / "private-name.wav", bytes(8000))
    settings = tmp_path / "console.yaml"
    settings.write_text("""
voice:
  stt:
    provider: openai_compatible
    base_url: https://mock.invalid/v1
    api_key: "${TEST_ASR_KEY}"
    model: custom
    language: ru
  wakeword:
    provider: http
    base_url: https://mock.invalid/wake
""")
    monkeypatch.setenv("TEST_ASR_KEY", "private-value")
    client = httpx.Client
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"text": "Test."})

    def offline(**kwargs):
        kwargs["transport"] = httpx.MockTransport(respond)
        return client(**kwargs)

    monkeypatch.setattr(httpx, "Client", offline)
    assert cli.main(["transcribe", str(path), "--config", str(settings)]) == 0
    assert capsys.readouterr().out == "Test.\n"
    request, = requests
    assert str(request.url) == "https://mock.invalid/v1/audio/transcriptions"
    assert request.headers["Authorization"] == "Bearer private-value"
    assert b"private-name" not in request.content
    assert b"custom" in request.content and b"RIFF" in request.content


def test_cli_broken_plugin_setup_redacts_error(tmp_path, capsys, monkeypatch, voice_packages):
    voice_packages("mic")
    module = SimpleNamespace(register=Mock(side_effect=RuntimeError("private-value")))
    monkeypatch.setitem(sys.modules, "broken_asr", module)
    monkeypatch.setenv("HOLOSTARK_PLUGINS", "broken_asr")
    with pytest.raises(SystemExit) as exc:
        cli.main(["transcribe", str(tmp_path / "test.wav")])
    assert exc.value.code == 1
    output = capsys.readouterr()
    assert "private-value" not in output.err and not output.out
    assert "configured speech providers" in output.err


@pytest.mark.parametrize("default,selector,expected", [
    ("second", [], "second"),
    ("second", ["--asr", "first"], "first"),
    ("removed", ["--asr", "first"], "first"),
])
def test_microphone_switch_cannot_redirect_file_audio(
        tmp_path, monkeypatch, capsys, recognizers, default, selector, expected):
    path = wav(tmp_path / "example.wav", bytes(8000))
    settings = tmp_path / "test.yaml"
    settings.write_text("microphone: {enabled: false}")
    monkeypatch.setenv("HOLOSTARK_DEFAULT_ASR", default)
    monkeypatch.setenv("HOLOSTARK_MIC", "off")
    assert cli.main(["transcribe", str(path), "--config", str(settings), *selector]) == 0
    assert capsys.readouterr().out == expected + "\n"
    recognizers[expected].finish.assert_called_once()
    for key, recognizer in recognizers.items():
        if key != expected:
            assert not recognizer.method_calls
