"""The agent CLI, plugin contracts and text console work without any voice backend."""

import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from packaging.requirements import Requirement

from holostark.app import create_app
from holostark.launcher import cli
from holostark.registry import build_registry

ROOT = Path(__file__).resolve().parents[1]


def test_install_extras_are_additive():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    extras = project["optional-dependencies"]

    def packages(name, platform="linux"):
        result = set()
        for req in map(Requirement, extras[name]):
            if req.marker and not req.marker.evaluate({"sys_platform": platform}):
                continue
            if req.name == project["name"]:
                for child in req.extras:
                    result.update(packages(child, platform))
            else:
                result.add(req.name)
        return result

    base = {Requirement(req).name for req in project["dependencies"]}
    assert {"rethinkdb", "filelock"} <= base
    assert base.isdisjoint({"numpy", "soxr", "PyAudioWPatch", "torch", "torchaudio", "onnxruntime"})
    for platform in ("linux", "darwin", "win32"):
        audio = {"numpy", "soxr"}
        capture = audio | {"PyAudioWPatch"} if platform == "win32" else set()
        assert packages("mic", platform) == audio
        assert packages("capture", platform) == capture
        assert packages("stt", platform) == audio
        assert packages("all", platform) == audio | capture
        assert not packages("tts", platform)
        assert not packages("board", platform)
    assert not {"lab", "evaluation"} & extras.keys()


def test_agent_console_imports_with_no_audio_packages(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("HOLOSTARK_")}
    env["HOLOSTARK_HOME"] = str(tmp_path)
    subprocess.run([sys.executable, "-I", "-B", "-c", """
import sys
sys.path.insert(0, sys.argv[1])
for module in ("numpy", "soxr", "pyaudiowpatch", "soundfile", "torch", "torchaudio", "onnxruntime",
               "huggingface_hub", "faster_whisper", "scipy", "av"):
    sys.modules[module] = None

from fastapi.testclient import TestClient
from holostark import agents, stt, tts
from holostark.asr import mask as old_stt
from holostark.tts import mask as old_tts
from holostark.app import create_app
from holostark.hub import cli
from holostark.agents import LocalAgent

assert agents.LocalAgent is LocalAgent
for public, legacy in ((stt, old_stt), (tts, old_tts)):
    for symbol in legacy.__all__:
        assert getattr(public, symbol) is getattr(legacy, symbol)
with TestClient(create_app(), base_url="http://127.0.0.1:8097") as client:
    status = client.get("/api/status").json()
    assert status["profile"] is None and status["default_speech"] == "off"
    assert status["providers"]["text"]
    assert not any(status["providers"][name] for name in ("asr", "wake", "speech"))
    assert client.app.state.executor is None
    assert client.get("/").status_code == 200
assert "holostark.asr.live_signal" not in sys.modules
assert "holostark.tts.streaming" not in sys.modules
""", str(ROOT / "src")], env=env, cwd=tmp_path, check=True, timeout=30)
    assert not (tmp_path / ".models").exists()


@pytest.mark.parametrize("stt", [False, True])
def test_packages_alone_never_select_a_voice(voice_packages, stt):
    voice_packages(*(["mic"] if stt else []))
    providers = build_registry().describe()
    assert not any(providers[name] for name in ("asr", "wake", "speech"))
    assert providers["text"]


def test_base_websocket_without_speech_selection(voice_packages):
    voice_packages()
    url = "http://127.0.0.1:8097"
    with TestClient(create_app(), base_url=url) as client:
        token = re.search('name="voice-token" content="([^"]+)', client.get("/").text)[1]
        with client.websocket_connect("ws://127.0.0.1:8097/dialogue", headers={"origin": url}) as ws:
            ws.send_json({"token": token})
            assert ws.receive_json()["type"] == "ready"


def test_missing_transcription_dependencies_explain_install(voice_packages, capsys):
    voice_packages()
    with pytest.raises(SystemExit) as exc:
        cli.main(["transcribe", "test.wav"])
    assert exc.value.code == 1
    assert "uv pip install 'holostark[stt]'" in capsys.readouterr().err


def test_checkout_workspace_keeps_extension_types_without_project_install(tmp_path):
    """Existing service managers can still launch the workspace from a checkout."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HOLOSTARK_", "DRAMA3_"))}
    env["HOLOSTARK_HOME"] = str(tmp_path)
    subprocess.run([sys.executable, "-IB", "-c", """
import sys
sys.modules["holostark"] = None
sys.path.insert(0, sys.argv[1])
from src.holostark.agent import AgentRegistry
from src.holostark.hub import __main__, extension, monitoring
from src.holostark.hub.api import serve
assert __main__.app is serve.app
assert serve.plugin is extension.plugin
assert extension.MonitorRegistry is monitoring.MonitorRegistry
assert extension.AgentRegistry is AgentRegistry
""", str(ROOT)], env=env, cwd=tmp_path, check=True, timeout=30)
