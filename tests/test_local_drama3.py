"""Check ownership of the local speech server without starting a native process."""
import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from src.holostark.app import _prepare_cues
from src.holostark.config import SpeechSettings
from src.holostark.launcher.native import LocalDrama3
from src.tts import drama3
from src.tts.mask import ISpeechProvider


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(drama3, "PROJECT_ROOT", tmp_path)
    monkeypatch.delenv("HOLOSTARK_DRAMA3_BASE_URL", raising=False)
    monkeypatch.delenv("DRAMA3_MODEL", raising=False)
    monkeypatch.setenv("DRAMA3_BACKEND", "cpu")
    monkeypatch.setenv("DRAMA3_OUTPUT", str(tmp_path / "out"))
    (tmp_path / "configs").mkdir()
    path = tmp_path / "configs/drama3.local.yaml"
    path.write_text("autostart: true\nmodel: weights.gguf\n")
    return path


def test_custom_local_weights_and_adapter(local, tmp_path, monkeypatch):
    local.write_text(local.read_text() + "adapter: voice\ncodec_batch_frames: 2\ndevice_sampling: true\n")
    settings = drama3.Settings.environment()
    assert settings.model == tmp_path / "weights.gguf"
    with pytest.raises(FileNotFoundError, match="adapter"):
        drama3.native_config(settings, {})
    folder = tmp_path / "voice"
    folder.mkdir()
    for name in ("adapter.json", "adapter.safetensors"):
        (folder / name).touch()
    options = drama3.native_config(settings, {})["models"][0]["session_options"]
    assert options["fish_drama3.lora"] == str(folder)
    assert options["fish_drama3.codec_batch_frames"] == 2
    assert options["fish_drama3.device_sampling"] is True
    monkeypatch.setenv("DRAMA3_MODEL", "override.gguf")
    assert drama3.Settings.environment().model == tmp_path / "override.gguf"


def test_bad_local_settings_are_rejected(local, tmp_path):
    local.write_text("autostart: 'false'\n")
    with pytest.raises(ValueError, match="drama3.local.yaml"):
        LocalDrama3.load(tmp_path)


@pytest.mark.parametrize("mode", ["missing", "remote", "existing", "owned", "failed"])
def test_console_speech_lifetime(local, monkeypatch, mode):
    if mode == "missing":
        local.unlink()
    if mode == "remote":
        monkeypatch.setenv("HOLOSTARK_DRAMA3_BASE_URL", "http://example.invalid/v1")
    connection = AsyncMock(side_effect=ConnectionRefusedError)
    if mode == "existing":
        writer = Mock(wait_closed=AsyncMock())
        connection = AsyncMock(return_value=(None, writer))
    monkeypatch.setattr(asyncio, "open_connection", connection)
    monkeypatch.setattr(drama3, "discover", lambda _: ({}, "0011", []))
    load = Mock(side_effect=OSError if mode == "failed" else None)
    close = Mock()
    monkeypatch.setattr(drama3.DramaEngine, "load", load)
    monkeypatch.setattr(drama3.DramaEngine, "close", close)

    async def run():
        async with drama3.DramaEngine.console_runtime():
            if mode == "owned":
                close.assert_not_called()

    asyncio.run(run())
    if mode == "existing":
        writer.close.assert_called_once()
        writer.wait_closed.assert_awaited_once()
    if mode in ("missing", "remote"):
        connection.assert_not_awaited()
    if mode in ("owned", "failed"):
        load.assert_called_once_with("0011")
        close.assert_called_once()
    else:
        load.assert_not_called()
        close.assert_not_called()


def test_model_cues_warm_only_fixed_wake_acknowledgements():
    registry = Mock()
    registry.default_speech.return_value = "drama3"
    provider = Mock(spec=ISpeechProvider)
    registry.create.return_value = provider
    settings = SpeechSettings(wake_reply="Ready.", repeat_wake_reply="Listening.")
    asyncio.run(_prepare_cues(registry, settings))
    provider.prepare.assert_awaited_once_with(("Ready.", "Listening."))


@pytest.mark.parametrize("speech,enabled", [("off", True), ("drama3", False), ("drama3", True)])
def test_preload_only_for_available_speech(speech, enabled):
    registry = Mock()
    registry.default_speech.return_value = speech
    provider = Mock(spec=ISpeechProvider)
    provider.prepare = AsyncMock()
    registry.create.return_value = provider
    settings = SpeechSettings(web_reply="Search" if enabled else None, board_reply=None, waiting_reply=None)
    asyncio.run(_prepare_cues(registry, settings))

    if not enabled:
        registry.default_speech.assert_not_called()
    if not enabled or speech == "off":
        registry.create.assert_not_called()
        provider.prepare.assert_not_awaited()
    else:
        registry.create.assert_called_once_with("speech", speech)
        provider.prepare.assert_awaited_once_with(("Search",))
