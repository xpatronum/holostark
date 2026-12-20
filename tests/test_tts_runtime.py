"""Standalone audio.cpp lifecycle without model downloads or hardware."""
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest

from src.runtime.audiocpp import AudioCppRuntime


def test_standalone_cli_uses_only_the_voice_manifest(tmp_path):
    import wave

    with wave.open(str(tmp_path / "0042.wav"), "wb") as file:
        file.setparams((1, 2, 16000, 0, "NONE", ""))
        file.writeframes(bytes(32000))
    (tmp_path / "train.jsonl").write_text(json.dumps({"audio": "0042.wav", "text": "Test."}))
    # Exercise the actual launcher in a fresh interpreter, stopping at the native binary.
    code = """
import sys
from src.holostark.launcher.cli import main
from src.runtime.audiocpp import AudioCppRuntime
def verify(self):
    assert self.config['models'][0]['default_voice_preset'] == '0042'
    assert self.port == 12345
    assert not {'soundfile', 'fastapi', 'torch'} & sys.modules.keys()
    print('ready')
AudioCppRuntime.serve = verify
main(['run', 'tts', '--backend', 'cpu', '--port', '12345'])
"""
    env = dict(os.environ, DRAMA3_REFERENCES="0042", DRAMA3_DATASET=str(tmp_path), DRAMA3_OUTPUT=str(tmp_path))
    result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert "ready" in result.stdout
    assert not list(tmp_path.glob("*.json"))


@pytest.fixture
def runtime(tmp_path):
    binary = tmp_path / "server"
    binary.touch()
    model = tmp_path / "weights"
    model.touch()
    config = {"backend": "cpu", "port": 0, "models": [
        {"id": "drama-3", "family": "fish_drama3", "path": str(model)}
    ]}
    return AudioCppRuntime(binary, tmp_path / "logs", config)


def test_managed_server_starts_once_and_deletes_private_config(runtime, monkeypatch):
    process = Mock(stderr=None)
    process.poll.return_value = None
    spawn = Mock(return_value=process)
    monkeypatch.setattr(subprocess, "Popen", spawn)
    client = Mock()
    client.getresponse.return_value.status = 200
    monkeypatch.setattr("src.runtime.audiocpp.HTTPConnection", Mock(return_value=client))
    runtime.start()
    runtime.start()
    client.request.assert_called_once_with("GET", "/health")
    client.close.assert_called_once()
    spawn.assert_called_once()
    path = Path(spawn.call_args.args[0][2])
    assert json.loads(path.read_text()) == runtime.config
    runtime.close()
    runtime.close()
    process.terminate.assert_called_once()
    assert not path.exists()


def test_start_failure_reaps_child(runtime, monkeypatch):
    process = Mock(stderr=None)
    process.poll.return_value = None
    monkeypatch.setattr(subprocess, "Popen", Mock(return_value=process))
    client = Mock()
    client.getresponse.return_value.status = 500
    monkeypatch.setattr("src.runtime.audiocpp.HTTPConnection", Mock(return_value=client))
    with pytest.raises(RuntimeError, match="HTTP 500"):
        runtime.start()
    client.close.assert_called_once()
    process.terminate.assert_called_once()
    process.wait.assert_called_once()
    assert not list(runtime.directory.iterdir())


def test_foreground_server_cleans_up_after_unexpected_exit(runtime, monkeypatch):
    process = Mock(stderr=None)
    process.poll.side_effect = [None, 42]
    process.wait.return_value = 42
    monkeypatch.setattr(subprocess, "Popen", Mock(return_value=process))
    monkeypatch.setattr(runtime, "_check_health", Mock())
    with pytest.raises(RuntimeError, match="exited with code 42"):
        runtime.serve()
    assert runtime.process is None
    assert not list(runtime.directory.iterdir())
