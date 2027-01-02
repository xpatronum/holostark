"""Plugins can opt into preparing fixed voice cues."""
import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from holostark.tts import ISpeechProvider
from src.holostark.app import _prepare_cues
from src.holostark.config import SpeechSettings


def test_model_cues_warm_only_fixed_wake_acknowledgements():
    registry = Mock()
    registry.default_speech.return_value = "custom"
    provider = Mock(spec=ISpeechProvider)
    registry.create.return_value = provider
    settings = SpeechSettings(wake_reply="Ready.", repeat_wake_reply="Listening.")
    asyncio.run(_prepare_cues(registry, settings))
    provider.prepare.assert_awaited_once_with(("Ready.", "Listening."))


@pytest.mark.parametrize("speech,enabled", [("off", True), ("custom", False), ("custom", True)])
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
