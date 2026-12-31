"""Factory registry. Only trusted server configuration can import plugin modules."""
from collections.abc import Callable
from functools import partial
from importlib import import_module
import os
import re

from holostark.stt import IRecognitionProvider, IWakeDetector
from holostark.tts import ISpeechProvider
from src.harness.direct import DirectHarness
from src.harness.mask import IAgentHarness
from src.llm.mask import ILLMProvider
from . import features
from .board import HoloStarReader, IBoardReader
from .config import (BoardSettings, Codex, ConsoleConfig, DisabledCues, Endpoint, Hermes,
                     ModelSettings, OpenAICompatible, ParallelCues, SpeechSettings, load_config)
from .cues import DisabledVoiceCues, IVoiceCueProvider, ParallelVoiceCues, SameTurnVoiceCues
from .errors import ProviderError
from .launcher.models import JarvisModel
from .mask import IRegistry, Provider


class Registry(IRegistry):
    # Keep one assistant selector for existing clients and text plugins.
    interfaces = {"text": (ILLMProvider, IAgentHarness), "speech": ISpeechProvider,
                  "asr": IRecognitionProvider, "wake": IWakeDetector}

    def __init__(self, *, speech_ready: Callable[[], bool] | None = None):
        self._speech_ready = speech_ready
        self._catalog: dict[str, dict[str, tuple[str, Callable[[], Provider]]]] = {
            kind: {} for kind in self.interfaces
        }

    def add(self, kind: str, key: str, label: str, factory: Callable[[], Provider]) -> None:
        if kind == "harness":
            kind = "text"
        if (kind not in self.interfaces or not re.fullmatch(r"[a-z0-9_-]{1,48}", key)
                or key == "off" or key in self._catalog[kind] or not callable(factory)
                or not isinstance(label, str) or not label.strip()):
            raise ValueError(f"Invalid or duplicate provider: {kind}/{key}")
        self._catalog[kind][key] = label, factory

    def prefer(self, kind: str, key: str) -> None:
        """Move an explicitly configured provider to the default position."""
        entries = self._catalog[kind]
        if key not in entries:
            raise ValueError(f"Unknown default provider for {kind}")
        self._catalog[kind] = {key: entries[key], **entries}

    def default_speech(self) -> str:
        if self._speech_ready is not None and not self._speech_ready():
            return "off"
        return super().default_speech()

    def describe(self) -> dict[str, dict[str, str]]:
        return {kind: {k: v[0] for k, v in entries.items()} for kind, entries in self._catalog.items()}

    def create(self, kind: str, key: str | None = None) -> Provider:
        if kind == "harness":
            provider = self.create("text", key)
            return DirectHarness(provider) if isinstance(provider, ILLMProvider) else provider
        entries = self._catalog.get(kind, {})
        if key is None:
            key = next(iter(entries), None)
        if not isinstance(key, str) or key not in entries:
            raise ProviderError("Неизвестный провайдер. Обновите страницу.")
        provider = entries[key][1]()
        if not isinstance(provider, self.interfaces[kind]):
            raise ProviderError("Плагин не поддерживает выбранный режим.")
        if isinstance(provider, ISpeechProvider) and (
            type(getattr(provider, "sample_rate", None)) is not int or not 8000 <= provider.sample_rate <= 96000
        ):
            raise ProviderError("Плагин озвучки должен задать частоту PCM от 8000 до 96000 Гц.")
        return provider


def _options(endpoint: Endpoint) -> dict:
    options = endpoint.model_dump(exclude={"type", "api_key"})
    if endpoint.api_key:
        options["api_key"] = endpoint.api_key.get_secret_value()
    return options


def _model(settings: ModelSettings) -> ILLMProvider:
    from src.llm.anthropic import AnthropicProvider
    from src.llm.openai_compatible import OpenAICompatibleProvider

    provider = OpenAICompatibleProvider if isinstance(settings, OpenAICompatible) else AnthropicProvider
    return provider(**_options(settings))


def build_voice_cue_provider(settings: SpeechSettings, harness: IAgentHarness) -> IVoiceCueProvider:
    source = settings.cue_provider
    if isinstance(source, DisabledCues):
        return DisabledVoiceCues()
    if isinstance(source, ParallelCues):
        return ParallelVoiceCues(_model(source.llm), settings.cue_prompts.parallel, source.timeout)
    return SameTurnVoiceCues(contextual=harness.supports_voice_cues and settings.model_cues is not None)


def _register_harness(registry: IRegistry, config: ConsoleConfig, board: IBoardReader | None, workers=None) -> None:
    from src.harness.codex import CodexHarness
    from src.harness.hermes import HermesHarness

    harness = config.harness
    if isinstance(harness, Codex):
        from .python_canvas import DockerPython

        runner = DockerPython(harness.python.timeout) if harness.python else None
        factory = partial(CodexHarness, model=harness.model, effort=harness.effort,
                          web_search=harness.web_search, board=board, python=runner, workers=workers)
        registry.add("harness", "codex", "Codex CLI", factory)
        return
    if isinstance(harness, Hermes):
        registry.add("harness", "hermes", "Hermes Agent", partial(HermesHarness, **_options(harness)))
    else:
        label = "OpenAI compatible" if isinstance(config.llm, OpenAICompatible) else "Anthropic"
        registry.add("harness", "direct", f"Direct · {label}", lambda: DirectHarness(_model(config.llm)))


def build_registry(config: ConsoleConfig | None = None, *, board: IBoardReader | None = None, workers=None) -> Registry:
    """Composition root. Factories run only when the user selects a provider."""
    config = config or load_config()
    # An explicitly configured HTTP server also works without the local Voice Lab.
    if os.getenv("HOLOSTARK_DRAMA3_BASE_URL") or not features.missing("lab"):
        from src.tts.streaming import Drama3Provider

        registry = Registry(speech_ready=lambda: Drama3Provider().available_by_default())
        registry.add("speech", "drama3", f"Drama 3 · {Drama3Provider.voice_id()}", partial(Drama3Provider, clips={}))
    else:
        registry = Registry()
    if board is None and isinstance(config.board, BoardSettings):
        board = HoloStarReader(config.board.port, socket=config.board.socket)
    _register_harness(registry, config, board, workers)
    microphone = config.microphone.active and not features.missing("mic")
    if microphone:
        from src.asr.live_gigaam import GigaAM

        registry.add("asr", "gigaam", "GigaAM v4", GigaAM)
    for name in os.getenv("HOLOSTARK_PLUGINS", "").split(","):
        if name.strip():
            import_module(name.strip()).register(registry)
    preferred = os.getenv("HOLOSTARK_DEFAULT_ASR")
    if preferred and config.microphone.active and registry.describe()["asr"]:
        registry.prefer("asr", preferred)
    # An explicitly configured plugin takes precedence over the installed model.
    model = JarvisModel()
    wake = config.microphone.wake_word
    if microphone and wake and model.path.is_file() and not registry.describe()["wake"]:
        from src.asr.wakeword import AudioCppWakeDetector

        registry.add("wake", "jarvis-v2", "Jarvis v2",
                     lambda: AudioCppWakeDetector(model.verified(), threshold=wake.threshold))
    return registry
