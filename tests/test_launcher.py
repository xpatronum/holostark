"""The launcher must detect capabilities without loading models or changing the host."""
import hashlib
from io import BytesIO
import json
import subprocess
import sys
from unittest.mock import Mock

import pytest

from src.holostark import config
from src.holostark.launcher import cli, models, native, platform


@pytest.mark.parametrize(("system", "release", "expected"), [
    ("linux", "6.8.0", "linux"), ("linux", "6.6.1-microsoft-standard-WSL2", "wsl"),
    ("win32", "10", "windows"), ("darwin", "23.1", "macos"),
])
def test_system_detection(monkeypatch, system, release, expected):
    monkeypatch.delenv("WSL_INTEROP", raising=False)
    monkeypatch.setattr(platform.sys, "platform", system)
    monkeypatch.setattr(platform.platform, "release", lambda: release)
    assert platform.system_name() == expected


def test_backend_requires_a_working_driver(monkeypatch):
    monkeypatch.setattr(platform.shutil, "which", lambda name: name)
    probe = Mock(return_value=subprocess.CompletedProcess([], 0, stdout=b"GPU\n"))
    monkeypatch.setattr(platform.subprocess, "run", probe)
    assert platform.Host("macos", "arm64").backend == "metal"
    assert platform.Host("macos", "x86_64").backend == "cpu"
    probe.assert_not_called()
    assert platform.Host("windows", "amd64").backend == "cuda"
    probe.side_effect = subprocess.TimeoutExpired("nvidia-smi", 4)
    assert platform.Host("wsl", "x86_64").backend == "cpu"


def test_cpu_build_persists_on_cuda_host(monkeypatch, tmp_path):
    monkeypatch.delenv("DRAMA3_BACKEND", raising=False)
    monkeypatch.delenv("AUDIOCPP_SERVER", raising=False)
    monkeypatch.setattr(native, "LAB_BUILD", tmp_path)
    (tmp_path / "bin").mkdir()
    native.lab_server("linux").touch()
    (tmp_path / "CMakeCache.txt").write_text("ENGINE_ENABLE_CUDA:BOOL=OFF\nENGINE_ENABLE_METAL:BOOL=OFF\n")
    host = Mock(system="linux", backend="cuda")
    assert cli._backend(host) == "cuda"
    assert cli._backend(host, runtime=True) == "cpu"
    assert cli._backend(host, "cuda", runtime=True) == "cuda"


def test_doctor_and_dry_run_are_read_only(monkeypatch, capsys, tmp_path):
    host = platform.Host("macos", "arm64")
    monkeypatch.delenv("DRAMA3_BACKEND", raising=False)
    monkeypatch.setattr(cli, "detect_host", lambda: host)
    monkeypatch.setattr(cli.capture, "detect_host", lambda: host)
    monkeypatch.setattr(native, "LAB_BUILD", tmp_path)
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=AssertionError))
    assert cli.main(["doctor", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["backend"] == "metal" and data["capture"] == "browser"
    assert not data["systemd"]
    assert cli.main(["setup", "lab", "mic", "--dry-run"]) == 0
    assert "setup lab (metal)" in capsys.readouterr().out
    for cmd in (["setup", "capture"], ["service", "lab"], ["run", "lab", "--port", "65536"]):
        with pytest.raises(SystemExit) as exc:
            cli.main(cmd)
        assert exc.value.code != 0


def test_sync_only_targets_project_environment(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "PROJECT", tmp_path)
    monkeypatch.setattr(cli, "_require", Mock())
    monkeypatch.setattr(cli.shutil, "which", lambda _: "uv")
    monkeypatch.delenv("UV_PROJECT_ENVIRONMENT", raising=False)
    (tmp_path / "uv.lock").touch()
    run = Mock()
    monkeypatch.setattr(cli.subprocess, "run", run)
    host = platform.Host("linux", "x86_64")
    cli._sync(["lab"], host)
    run.assert_not_called()
    monkeypatch.setattr(sys, "prefix", str(tmp_path / ".venv"))
    cli._sync(["mic", "evaluation"], host)
    run.assert_called_once_with(["uv", "sync", "--locked", "--inexact", "--extra", "mic",
                                 "--extra", "evaluation"], cwd=tmp_path, check=True)


def test_model_install_validates_and_preserves_existing_data(monkeypatch, tmp_path):
    monkeypatch.setattr(models, "ROOT", tmp_path)
    digest = hashlib.sha256(b"valid").hexdigest()
    monkeypatch.setattr(models, "MIC_FILES", {"check/model": ("https://example.invalid", digest)})
    fetch = Mock(side_effect=[BytesIO(b"bad"), BytesIO(b"valid")])
    monkeypatch.setattr(models, "urlopen", fetch)
    path = tmp_path / ".models/check/model"
    with pytest.raises(RuntimeError, match="SHA-256"):
        models.mic_weights()
    assert not path.exists()
    models.mic_weights()
    models.mic_weights()
    assert path.read_bytes() == b"valid"
    path.write_bytes(b"keep")
    with pytest.raises(RuntimeError, match="SHA-256"):
        models.mic_weights()
    assert path.read_bytes() == b"keep" and fetch.call_count == 2


def test_jarvis_install_local_and_hub(monkeypatch, tmp_path):
    monkeypatch.setattr(models, "ROOT", tmp_path)
    monkeypatch.setattr(models.JarvisModel, "digest", hashlib.sha256(b"valid").hexdigest())
    model = models.JarvisModel()
    local = tmp_path / "local.gguf"
    local.write_bytes(b"valid")
    fetch = Mock(return_value=BytesIO(b"valid"))
    monkeypatch.setattr(models, "urlopen", fetch)
    monkeypatch.setattr(cli, "_sync", Mock())
    monkeypatch.setattr(cli.shutil, "which", lambda name: name)
    monkeypatch.setattr(native, "setup_mic", Mock())
    assert cli.main(["setup", "mic", "--no-download", "--wake-model", str(local)]) == 0
    assert model.verified().read_bytes() == local.read_bytes()
    fetch.assert_not_called()
    model.path.unlink()
    for _ in range(2):
        model.install("hf://example/wake")
    fetch.assert_called_once_with("https://huggingface.co/example/wake/resolve/main/jarvis-v2.gguf", timeout=90)
    model.path.write_bytes(b"keep")
    with pytest.raises(RuntimeError, match="SHA-256"):
        model.install(str(local))
    assert model.path.read_bytes() == b"keep"


def test_jarvis_rejects_invalid_source_and_corrupt_weights(monkeypatch, tmp_path):
    monkeypatch.setattr(models, "ROOT", tmp_path)
    fetch = Mock(return_value=BytesIO(b"bad"))
    monkeypatch.setattr(models, "urlopen", fetch)
    model = models.JarvisModel()
    with pytest.raises(ValueError):
        model.install("hf://example/../../repo")
    with pytest.raises(SystemExit):
        cli.main(["setup", "mic", "--no-download", "--wake-model", "hf://example/wake"])
    with pytest.raises(SystemExit):
        cli.main(["setup", "board", "--wake-model", "source.gguf"])
    cli.main(["setup", "mic", "--dry-run", "--wake-model", "hf://example/wake"])
    fetch.assert_not_called()
    with pytest.raises(RuntimeError, match="SHA-256"):
        model.install("hf://example/wake")
    assert not model.path.exists()


def test_mic_does_not_download_drama(monkeypatch):
    setup = Mock()
    monkeypatch.setattr(cli, "_sync", Mock())
    monkeypatch.setattr(cli.shutil, "which", lambda name: name)
    monkeypatch.setattr(native, "setup_mic", setup)
    monkeypatch.setattr(native, "setup_lab", Mock(side_effect=AssertionError))
    monkeypatch.setattr(models, "mic_weights", Mock(side_effect=AssertionError))
    cli.main(["setup", "mic", "--no-download"])
    setup.assert_called_once_with()


@pytest.mark.parametrize(("system", "interop", "wasapi"), [
    ("macos", False, False), ("linux", False, False), ("windows", False, True),
    ("wsl", True, True), ("wsl", False, False),
])
def test_voice_preset_selects_available_capture(monkeypatch, system, interop, wasapi):
    monkeypatch.setattr(cli.capture, "windows_command", lambda: ["py.exe"] if interop else None)
    selected = cli._features(["voice", "evaluation", "mic"], platform.Host(system, "x86_64"))
    assert selected == ["lab", "mic", *(["capture"] if wasapi else []), "evaluation"]


@pytest.mark.parametrize(("flag", "view"), [("--board", "board"), ("--no-board", "off")])
def test_screen_is_a_console_option(monkeypatch, tmp_path, flag, view, voice_packages):
    voice_packages("mic")
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli.os, "chdir", Mock())
    monkeypatch.setattr(cli.os, "environ", {})
    execute = Mock()
    monkeypatch.setattr(cli.os, "execv", execute)
    monkeypatch.setattr(config, "ROOT", tmp_path)
    prepare = Mock()
    monkeypatch.setattr(cli.MicrophoneSetup, "ensure", prepare)
    host = platform.Host("linux", "x86_64")
    cli._run(cli._parser().parse_args(["run", flag]), host)
    prepare.assert_called_once_with(host)
    command = execute.call_args.args[1]
    assert "src.holostark.app:app" in command
    assert command[command.index("--port") + 1] == "8097"
    assert cli.os.environ["HOLOSTARK_DISPLAY"] == view
    assert "board" not in cli.FEATURES and "board" not in cli.services.TEMPLATES


def test_agent_flag_uses_the_caller_directory_before_switching_home(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setattr(cli.os, "environ", {})
    monkeypatch.setattr(cli.os, "execv", Mock())
    host = platform.Host("linux", "x86_64")
    cli._run(cli._parser().parse_args(["run", "--no-mic", "--agents", "plugins"]), host)
    assert cli.os.environ["HOLOSTARK_CONSOLE_AGENTS"] == str(tmp_path / "plugins")
    for args in (["run", "lab", "--agents"], ["run", "--no-board", "--agents"]):
        with pytest.raises(ValueError):
            cli._run(cli._parser().parse_args(args), host)
