"""Synthetic PCM only. No microphones, downloaded weights or external processes."""

import wave
from unittest.mock import Mock, call

import numpy as np
import pytest

from holostark.stt import IRecognitionProvider
from src.asr import transcribe
from src.holostark.launcher import cli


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


def test_cli_is_local_and_never_installs_models(tmp_path, monkeypatch, voice_packages, capsys):
    voice_packages("mic")
    path = wav(tmp_path / "test.wav", bytes(3200))
    monkeypatch.setattr(transcribe, "WEIGHTS", tmp_path / "absent.gguf")
    with pytest.raises(SystemExit) as exc:
        cli.main(["transcribe", str(path)])
    assert exc.value.code == 1
    assert "holostark setup stt" in capsys.readouterr().err
    recognize = Mock(return_value="local result")
    monkeypatch.setattr(transcribe, "transcribe", recognize)
    assert cli.main(["transcribe", str(path)]) == 0
    recognize.assert_called_once_with(path)
    assert capsys.readouterr().out == "local result\n"
