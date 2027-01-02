"""The console and diagnostics never install a voice engine or start its services."""
import json
from pathlib import Path
import subprocess
from unittest.mock import Mock

import pytest

from src.holostark import config
from src.holostark.launcher import cli, platform


@pytest.mark.parametrize(("system", "release", "expected"), [
    ("linux", "6.8.0", "linux"), ("linux", "6.6.1-microsoft-standard-WSL2", "wsl"),
    ("win32", "10", "windows"), ("darwin", "23.1", "macos"),
])
def test_system_detection(monkeypatch, system, release, expected):
    monkeypatch.delenv("WSL_INTEROP", raising=False)
    monkeypatch.setattr(platform.sys, "platform", system)
    monkeypatch.setattr(platform.platform, "release", lambda: release)
    assert platform.system_name() == expected


def test_doctor_and_dry_run_are_read_only(monkeypatch, capsys, tmp_path):
    host = platform.Host("wsl", "x86_64")
    monkeypatch.setattr(cli, "detect_host", lambda: host)
    monkeypatch.setattr(cli.capture, "detect_host", lambda: host)
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli.capture, "ROOT", tmp_path)
    monkeypatch.setattr(cli.shutil, "which", lambda name: name)
    monkeypatch.setattr(subprocess, "Popen", Mock(side_effect=AssertionError))
    monkeypatch.setattr(cli, "load_config", Mock(side_effect=AssertionError))
    monkeypatch.setenv("HOLOSTARK_PLUGINS", "unavailable")
    monkeypatch.setenv("HOLOSTARK_SPEEX_LIBRARY", str(tmp_path / "private-path"))
    assert cli.main(["doctor", "--json"]) == 0
    report = capsys.readouterr().out
    assert "private-path" not in report
    data = json.loads(report)
    assert data["capture"] == "browser"
    assert set(data["missing_modules"]) == {"mic"}
    assert {"mic_weights", "wake_model", "lab_weights", "lab_server", "backend", "local_speech"}.isdisjoint(data)
    assert cli.main(["setup", "capture", "--dry-run"]) == 0
    assert "setup capture" in capsys.readouterr().out
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("args", [
    ["setup", "tts"], ["setup", "lab"], ["service", "lab"], ["run", "lab"],
    ["setup", "--dry-run", "tts"], ["run", "--no-mic", "lab"], ["setup", "evaluation"],
])
def test_retired_speech_commands_explain_external_setup(monkeypatch, capsys, args):
    monkeypatch.setattr(cli, "detect_host", Mock(side_effect=AssertionError))
    with pytest.raises(SystemExit) as exc:
        cli.main(args)
    assert exc.value.code == 2
    assert "voice.tts" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["stt", "mic", "voice", "all"])
def test_retired_input_commands_explain_external_setup(monkeypatch, capsys, name):
    monkeypatch.setattr(cli, "detect_host", Mock(side_effect=AssertionError))
    with pytest.raises(SystemExit) as exc:
        cli.main(["setup", name, "--dry-run"])
    assert exc.value.code == 2
    assert "voice.stt" in capsys.readouterr().err


@pytest.mark.parametrize(("system", "interop", "supported"), [
    ("macos", False, False), ("linux", False, False), ("windows", False, True),
    ("wsl", True, True), ("wsl", False, False),
])
def test_only_explicit_capture_setup_runs_windows_helper(monkeypatch, voice_packages, system, interop, supported):
    voice_packages("capture")
    monkeypatch.setattr(cli, "detect_host", lambda: platform.Host(system, "x86_64"))
    monkeypatch.setattr(cli.shutil, "which", lambda name: name if interop else None)
    setup = Mock()
    monkeypatch.setattr(cli.capture, "setup_capture", setup)
    if supported:
        assert cli.main(["setup", "capture"]) == 0
        setup.assert_called_once_with()
    else:
        with pytest.raises(SystemExit):
            cli.main(["setup", "capture"])
        setup.assert_not_called()


def test_explicit_speex_location(monkeypatch, tmp_path):
    monkeypatch.setattr(cli.capture, "ROOT", tmp_path)
    monkeypatch.setattr(cli.capture, "detect_host", lambda: platform.Host("wsl", "x86_64"))
    monkeypatch.delenv("HOLOSTARK_SPEEX_LIBRARY", raising=False)
    assert cli.capture.speex_library() == tmp_path / "lib" / "libspeexdsp.so.1"
    library = tmp_path / "path with spaces" / "library.so"
    monkeypatch.setenv("HOLOSTARK_SPEEX_LIBRARY", str(library))
    assert cli.capture.speex_library() == library


@pytest.mark.parametrize(("flag", "view"), [("--board", "board"), ("--no-board", "off")])
def test_screen_is_a_console_option(monkeypatch, tmp_path, flag, view, voice_packages):
    voice_packages("mic")
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli.os, "chdir", Mock())
    monkeypatch.setattr(cli.os, "environ", {})
    monkeypatch.setattr(subprocess, "Popen", Mock(side_effect=AssertionError))
    execute = Mock()
    monkeypatch.setattr(cli.os, "execv", execute)
    monkeypatch.setattr(config, "ROOT", tmp_path)
    host = platform.Host("linux", "x86_64")
    cli._run(cli._parser().parse_args(["run", "console", flag]), host)
    execute.assert_called_once()
    command = execute.call_args.args[1]
    assert "src.holostark.app:app" in command
    assert command[command.index("--port") + 1] == "8097"
    assert command[command.index("--host") + 1] == "127.0.0.1"
    assert cli.os.environ["HOLOSTARK_DISPLAY"] == view
    assert not list(tmp_path.iterdir())


def test_agent_flag_uses_the_caller_directory_before_switching_home(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    workspace = tmp_path / "workspace"
    monkeypatch.setattr(cli, "ROOT", workspace)
    monkeypatch.setattr(config, "ROOT", workspace)
    monkeypatch.setattr(cli.os, "environ", {})
    monkeypatch.setattr(cli.os, "execv", Mock())
    host = platform.Host("linux", "x86_64")
    cli._run(cli._parser().parse_args(["run", "--no-mic", "--agents", "plugins"]), host)
    assert Path.cwd() == workspace
    assert cli.os.environ["HOLOSTARK_MIC"] == "off"
    assert cli.os.environ["HOLOSTARK_CONSOLE_AGENTS"] == str(tmp_path / "plugins")
    with pytest.raises(ValueError, match="--agents requires"):
        cli._run(cli._parser().parse_args(["run", "--no-board", "--agents"]), host)
    with pytest.raises(ValueError, match="Port"):
        cli._run(cli._parser().parse_args(["run", "--port", "65536"]), host)
