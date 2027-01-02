"""Portable capture setup checks. No devices, installs or Windows processes."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from holostark.asr import capture
from holostark.launcher import capture as setup


@pytest.fixture
def host(tmp_path, monkeypatch):
    monkeypatch.delenv("HOLOSTARK_SPEEX_LIBRARY", raising=False)
    platform = SimpleNamespace(system="wsl")
    monkeypatch.setattr(setup, "detect_host", lambda: platform)
    monkeypatch.setattr(setup, "ROOT", tmp_path)
    monkeypatch.setattr(setup.shutil, "which", Mock(return_value="found"))
    monkeypatch.setattr(setup.subprocess, "check_output", Mock())
    monkeypatch.setattr(setup.subprocess, "run", Mock())
    return platform


@pytest.mark.parametrize("system", ["macos", "linux", "other"])
def test_browser_only_platforms_skip_wasapi(host, system):
    host.system = system
    assert capture.windows_command() is None
    with pytest.raises(RuntimeError, match="browser"):
        setup.setup_capture()
    setup.subprocess.check_output.assert_not_called()
    setup.subprocess.run.assert_not_called()


def test_windows_uses_active_environment_without_wsl_target(host):
    host.system = "windows"
    setup.setup_capture()
    assert setup.speex_library().name == "libspeexdsp.dll"
    setup.subprocess.check_output.assert_not_called()
    setup.subprocess.run.assert_called_once_with(
        [setup.sys.executable, "-I", "-B", "-u", str(setup.HELPER), "--list"],
        check=True, timeout=15,
    )


def test_missing_wsl_interop_and_missing_echo_library_fall_back_to_browser(host):
    setup.subprocess.check_output.side_effect = OSError()
    assert capture.windows_command() is None
    setup.subprocess.check_output.reset_mock()
    assert capture.endpoints(["py.exe"]) is None
    setup.subprocess.check_output.assert_not_called()
    setup.shutil.which.return_value = None
    with pytest.raises(RuntimeError, match="interop"):
        setup.setup_capture()
    setup.subprocess.run.assert_not_called()


@pytest.mark.parametrize("version,needs_install", [("2.0", False), ("0.1", True)])
def test_wsl_uses_isolated_target_only_when_outdated(host, monkeypatch, tmp_path, version, needs_install):
    helper = r"C:\Program Files\HoloStark\windows_capture.py"
    target = r"C:\Test user\voice\cpython-312"
    monkeypatch.setattr(setup, "PROJECT", tmp_path)
    monkeypatch.setattr(setup.metadata, "requires", lambda name: [
        "other-dep", "unrelated; extra == 'board'",
        "some-pkg>=1,<3; sys_platform == 'win32' and extra == 'capture'",
    ])
    setup.subprocess.check_output.side_effect = [
        helper + "\r\n", json.dumps({"target": target, "installed": {"Some_Pkg": version}}),
    ]
    setup.setup_capture()
    assert setup.speex_library().name == "libspeexdsp.so.1"
    command = ["py.exe", "-3", "-I", "-S", "-B", "-u", helper]
    assert setup.subprocess.check_output.call_args.args[0] == [*command, "--inventory"]
    calls = setup.subprocess.run.call_args_list
    assert len(calls) == 1 + needs_install
    if needs_install:
        install = calls[0].args[0]
        assert install[:5] == ["py.exe", "-3", "-I", "-m", "pip"]
        assert install[install.index("--target") + 1:] == [target, "--upgrade", "some-pkg<3,>=1"]
    assert calls[-1].args[0] == [*command, "--list"]


def test_wsl_reuses_source_capture_extra(host):
    requirements = setup._capture_requirements()
    assert {req.name.lower() for req in requirements} >= {"pyaudiowpatch", "numpy", "soxr"}
    assert all(not req.marker or req.marker.evaluate({"sys_platform": "win32"}) for req in requirements)
    assert setup.HELPER.is_file()
