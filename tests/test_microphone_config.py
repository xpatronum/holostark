"""Offline checks of one-command microphone setup and console configuration."""

from hashlib import sha256
from io import BytesIO
import os
from unittest.mock import Mock

import pytest

from src.asr import wakeword
from src.holostark import config
from src.holostark.launcher import cli, models, native, platform
from src.holostark.registry import build_registry


@pytest.fixture
def managed(monkeypatch, tmp_path, voice_packages):
    voice_packages("mic")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(os, "environ", os.environ.copy())
    for key in ("HOLOSTARK_CONFIG", "HOLOSTARK_MIC", "HOLOSTARK_PLUGINS"):
        monkeypatch.delenv(key, raising=False)
    for module in (config, cli, models):
        monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(native, "MIC_BUILD", tmp_path / "build")
    monkeypatch.setattr(cli, "detect_host", lambda: platform.Host("linux", "x86_64"))
    monkeypatch.setattr(cli.shutil, "which", lambda name: name)
    monkeypatch.setattr(cli, "_sync", Mock())
    monkeypatch.setattr(cli.os, "execv", Mock())
    monkeypatch.setattr(native, "setup_mic", Mock())
    monkeypatch.setattr(native, "setup_lab", Mock(side_effect=AssertionError))
    monkeypatch.setattr(models, "MIC_FILES", {"fixture": ("https://example.invalid", sha256(b"mic").hexdigest())})
    monkeypatch.setattr(models.JarvisModel, "digest", sha256(b"jarvis").hexdigest())
    monkeypatch.setattr(models, "urlopen", Mock(side_effect=[BytesIO(b"mic"), BytesIO(b"jarvis")]))
    path = tmp_path / "configs/console.local.yaml"
    path.parent.mkdir()
    return path


def test_plain_run_does_not_install_voice_or_download_assets(managed, voice_packages):
    voice_packages()
    assert cli.main(["run"]) == 0
    cli._sync.assert_not_called()
    native.setup_mic.assert_not_called()
    models.urlopen.assert_not_called()
    assert not (models.ROOT / ".models").exists()
    cli.os.execv.assert_called_once()


def test_run_with_stt_bootstraps_then_reuses_offline(managed):
    assert cli.main(["run"]) == 0
    cli._sync.assert_not_called()
    native.setup_mic.assert_called_once()
    assert models.urlopen.call_args.args[0] == (
        "https://huggingface.co/justatom/holostark-jarvis-v2-gguf/resolve/main/jarvis-v2.gguf")
    assert models.JarvisModel().verified().read_bytes() == b"jarvis"
    assert models.urlopen.call_count == 2

    lib = native.mic_library("linux")
    lib.parent.mkdir(parents=True)
    lib.touch()
    assert cli.main([]) == 0
    cli._sync.assert_not_called()
    native.setup_mic.assert_called_once()
    assert models.urlopen.call_count == 2
    assert cli.os.execv.call_count == 2


@pytest.mark.parametrize("args,env,settings", [
    (["--no-mic"], "auto", "enabled: true"),
    ([], "off", "enabled: true"),
    ([], "auto", "enabled: false"),
    ([], "auto", "auto_setup: false"),
])
def test_run_can_skip_all_installation(managed, monkeypatch, args, env, settings):
    managed.write_text(f"microphone: {{{settings}}}")
    monkeypatch.setenv("HOLOSTARK_MIC", env)
    monkeypatch.setattr(cli, "_missing", Mock(side_effect=AssertionError))
    assert cli.main(["run", *args]) == 0
    native.setup_mic.assert_not_called()
    models.urlopen.assert_not_called()
    assert not (models.ROOT / ".models").exists()
    active = settings == "auto_setup: false"
    assert config.load_config().microphone.active == active
    model = models.JarvisModel()
    model.path.parent.mkdir(parents=True)
    model.path.write_bytes(b"jarvis")
    assert bool(build_registry().describe()["wake"]) == active


def test_local_mic_config_and_explicit_precedence(managed, monkeypatch):
    managed.write_text("microphone: {enabled: false}")
    other = managed.with_name("other.yaml")
    other.write_text("microphone: {wake_word: {source: ./model.gguf, threshold: 0.76}}")
    other.with_name("model.gguf").write_bytes(b"jarvis")
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(managed))
    cli.main(["run", "--config", str(other)])
    models.urlopen.assert_called_once_with("https://example.invalid", timeout=90)
    detector = Mock()
    monkeypatch.setattr(wakeword, "AudioCppWakeDetector", detector)
    registry = build_registry()
    assert registry.describe()["wake"] == {"jarvis-v2": "Jarvis v2"}
    detector.assert_not_called()
    instance = Mock(spec=wakeword.IWakeDetector)
    detector.return_value = instance
    assert registry.create("wake") is instance
    detector.assert_called_once_with(models.JarvisModel().path, threshold=0.76)


def test_disable_jarvis_even_when_cached(managed):
    managed.write_text("microphone: {wake_word: null}")
    model = models.JarvisModel()
    model.path.parent.mkdir(parents=True)
    model.path.write_bytes(b"untouched")
    cli.main(["run"])
    assert config.load_config().microphone.active
    assert build_registry().describe()["wake"] == {}
    models.urlopen.assert_called_once_with("https://example.invalid", timeout=90)
    assert model.path.read_bytes() == b"untouched"


def test_first_run_preserves_invalid_cache_and_stops_before_server(managed):
    model = models.JarvisModel()
    model.path.parent.mkdir(parents=True)
    model.path.write_bytes(b"keep")
    with pytest.raises(SystemExit):
        cli.main(["run"])
    assert model.path.read_bytes() == b"keep"
    cli.os.execv.assert_not_called()


@pytest.mark.parametrize("bad", ["{enabled: 'yes'}", "{wake_word: {threshold: 1}}",
                                 "{wake_word: {source: https://invalid/private-value}}"])
def test_config_errors_precede_setup(managed, bad):
    managed.write_text("microphone: " + bad)
    with pytest.raises(ValueError, match="microphone") as exc:
        cli._run(cli._parser().parse_args(["run"]), cli.detect_host())
    assert "private-value" not in str(exc.value)
    models.urlopen.assert_not_called()
    native.setup_mic.assert_not_called()


def test_upgrade_recognizer_without_wake_support(managed):
    lib = native.mic_library("linux")
    lib.parent.mkdir(parents=True)
    lib.touch()
    cache = native.MIC_BUILD / "CMakeCache.txt"
    cache.write_text("AUDIOCPP_MODELS:STRING=gigaam_asr\n")
    assert native.mic_ready("linux", wake=False)
    assert not native.mic_ready("linux", wake=True)
    cache.write_text("AUDIOCPP_MODELS:STRING=gigaam_asr,open_wake_word\n")
    assert native.mic_ready("linux", wake=True)


def test_missing_build_tool_reports_keyboard_option(managed, monkeypatch, capsys):
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    with pytest.raises(SystemExit):
        cli.main(["run"])
    assert "--no-mic" in capsys.readouterr().err
    cli._sync.assert_not_called()
    models.urlopen.assert_not_called()
