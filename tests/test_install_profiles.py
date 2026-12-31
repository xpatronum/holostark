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

from src.holostark.app import create_app
from src.holostark.launcher import cli
from src.holostark.launcher.platform import Host
from src.holostark.registry import build_registry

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
    assert base.isdisjoint(packages("all"))
    assert {"numpy", "soxr", "torch", "torchaudio", "onnxruntime"} <= packages("stt")
    assert "PyAudioWPatch" not in packages("stt")
    assert "PyAudioWPatch" in packages("stt", "win32")
    assert {"soundfile", "huggingface-hub"} <= packages("tts") == packages("lab")
    assert packages("stt") & packages("tts") == {"numpy"}
    assert packages("all") == packages("stt") | packages("tts") | packages("evaluation")


def test_agent_console_imports_with_no_audio_packages(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HOLOSTARK_", "DRAMA3_"))}
    env["HOLOSTARK_HOME"] = str(tmp_path)
    subprocess.run([sys.executable, "-I", "-B", "-c", """
import sys
sys.path.insert(0, sys.argv[1])
for module in ("numpy", "soxr", "soundfile", "torch", "torchaudio", "onnxruntime",
               "huggingface_hub", "faster_whisper", "scipy", "av"):
    sys.modules[module] = None

from fastapi.testclient import TestClient
from holostark import agents, stt, tts
from src.asr import mask as old_stt
from src.tts import mask as old_tts
from src.holostark.app import create_app
from src.holostark.hub import cli
from src.holostark.sdk import LocalAgent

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
assert "src.asr.live_signal" not in sys.modules
assert "src.tts.drama3" not in sys.modules
""", str(ROOT)], env=env, cwd=tmp_path, check=True, timeout=30)
    assert not (tmp_path / ".models").exists()


@pytest.mark.parametrize("stt,tts", [(False, False), (True, False), (False, True), (True, True)])
def test_builtin_providers_follow_installed_packages(voice_packages, stt, tts):
    available = {"mic": stt, "lab": tts}
    voice_packages(*(name for name, enabled in available.items() if enabled))
    providers = build_registry().describe()
    assert ("gigaam" in providers["asr"]) == stt
    assert ("drama3" in providers["speech"]) == tts
    assert providers["text"]


def test_base_can_use_an_explicit_speech_endpoint(voice_packages, monkeypatch):
    voice_packages()
    monkeypatch.setenv("HOLOSTARK_DEFAULT_ASR", "gigaam")
    monkeypatch.setenv("HOLOSTARK_DRAMA3_BASE_URL", "https://example.invalid/v1")
    providers = build_registry()
    assert providers.default_speech() == "drama3"
    assert not providers.describe()["asr"]


def test_base_websocket_without_speech_selection(voice_packages):
    voice_packages()
    url = "http://127.0.0.1:8097"
    with TestClient(create_app(), base_url=url) as client:
        token = re.search('name="voice-token" content="([^"]+)', client.get("/").text)[1]
        with client.websocket_connect("ws://127.0.0.1:8097/dialogue", headers={"origin": url}) as ws:
            ws.send_json({"token": token})
            assert ws.receive_json()["type"] == "ready"


def test_setup_presets_select_capture_only_on_supported_hosts(monkeypatch):
    linux, windows, wsl = (Host(name, "x86_64") for name in ("linux", "windows", "wsl"))
    assert cli._features(["stt"], linux) == ["mic"]
    assert cli._features(["tts"], windows) == ["lab"]
    assert cli._features(["stt", "mic"], windows) == ["mic", "capture"]
    assert cli._features(["all"], linux) == ["lab", "mic", "evaluation"]
    monkeypatch.setattr(cli.capture, "windows_command", lambda: None)
    assert cli._features(["stt"], wsl) == ["mic"]
    monkeypatch.setattr(cli.capture, "windows_command", lambda: ["py.exe"])
    assert cli._features(["all"], wsl) == ["lab", "mic", "evaluation", "capture"]


@pytest.mark.parametrize("args,extra", [(["transcribe", "test.wav"], "stt"), (["run", "lab"], "tts")])
def test_missing_voice_command_explains_install(voice_packages, capsys, args, extra):
    voice_packages()
    with pytest.raises(SystemExit) as exc:
        cli.main(args)
    assert exc.value.code == 1
    assert f"uv pip install 'holostark[{extra}]'" in capsys.readouterr().err
