"""Factory registry. Only trusted server configuration can import plugin modules."""
from collections.abc import Callable
from functools import partial
from importlib import import_module
import os
import re

from .stt import IRecognitionProvider, ISpeakerEncoder, IWakeDetector
from .tts import ISpeechProvider
from .harness.direct import DirectHarness
from .harness.mask import IAgentHarness
from .llm.mask import ILLMProvider
from .board import HoloStarReader, IBoardReader
from .config import (BoardSettings, Codex, ConsoleConfig, DisabledCues, Endpoint, Hermes,
                     ModelSettings, OpenAICompatible, ParallelCues, SpeechSettings, WakeEndpoint, load_config)
from .cues import DisabledVoiceCues, IVoiceCueProvider, ParallelVoiceCues, SameTurnVoiceCues
from .errors import ProviderError
from .mask import IRegistry, Provider


class Registry(IRegistry):
    # Keep one assistant selector for existing clients and text plugins.
    interfaces = {"text": (ILLMProvider, IAgentHarness), "speech": ISpeechProvider,
                  "asr": IRecognitionProvider, "wake": IWakeDetector, "speaker": ISpeakerEncoder}

    def __init__(self):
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
        try:
            provider = entries[key][1]()
        except Exception:
            # Factory failures can include credentials or internal endpoints.
            if kind == "speech":
                raise ProviderError("Не удалось подключить озвучку.") from None
            if kind in ("asr", "wake", "speaker"):
                raise ProviderError("Не удалось подключить голосовой ввод.") from None
            raise
        if not isinstance(provider, self.interfaces[kind]):
            raise ProviderError("Плагин не поддерживает выбранный режим.")
        if isinstance(provider, ISpeechProvider) and (
            type(getattr(provider, "sample_rate", None)) is not int or not 8000 <= provider.sample_rate <= 96000
        ):
            raise ProviderError("Плагин озвучки должен задать частоту PCM от 8000 до 96000 Гц.")
        return provider


def _options(endpoint: Endpoint) -> dict:
    options = endpoint.model_dump(exclude={"type", "api_key", "provider", "label"})
    if endpoint.api_key:
        options["api_key"] = endpoint.api_key.get_secret_value()
    return options


def _model(settings: ModelSettings) -> ILLMProvider:
    from .llm.anthropic import AnthropicProvider
    from .llm.openai_compatible import OpenAICompatibleProvider

    provider = OpenAICompatibleProvider if isinstance(settings, OpenAICompatible) else AnthropicProvider
    return provider(**_options(settings))


def build_voice_cue_provider(settings: SpeechSettings, harness: IAgentHarness) -> IVoiceCueProvider:
    source = settings.cue_provider
    if isinstance(source, DisabledCues):
        return DisabledVoiceCues()
    if isinstance(source, ParallelCues):
        return ParallelVoiceCues(_model(source.llm), settings.cue_prompts.parallel, source.timeout)
    return SameTurnVoiceCues(contextual=harness.supports_voice_cues and settings.model_cues is not None)


def _harness_factory(
    config: ConsoleConfig, board: IBoardReader | None = None, workers=None
) -> tuple[str, str, Callable[[], IAgentHarness]]:
    from .harness.codex import CodexHarness
    from .harness.hermes import HermesHarness

    harness = config.harness
    if isinstance(harness, Codex):
        from .python_canvas import DockerPython

        runner = DockerPython(harness.python.timeout) if harness.python else None
        factory = partial(CodexHarness, model=harness.model, effort=harness.effort,
                          web_search=harness.web_search, board=board, python=runner, workers=workers)
        return "codex", "Codex CLI", factory
    if isinstance(harness, Hermes):
        return "hermes", "Hermes Agent", partial(HermesHarness, **_options(harness))
    label = "OpenAI compatible" if isinstance(config.llm, OpenAICompatible) else "Anthropic"
    return "direct", f"Direct · {label}", lambda: DirectHarness(_model(config.llm))


def build_harness(config: ConsoleConfig) -> IAgentHarness:
    """One explicit agent provider. No console plugins, board or audio initialization."""
    _, _, factory = _harness_factory(config)
    return factory()


def build_registry(config: ConsoleConfig | None = None, *, board: IBoardReader | None = None,
                   workers=None, select_asr: bool = True) -> Registry:
    """Composition root. Factories run only when the user selects a provider."""
    config = config or load_config()
    registry = Registry()
    if voice := config.voice.tts:
        from .tts.streaming import SpeechClient

        registry.add("speech", "tts", voice.label, partial(SpeechClient, type=voice.provider, **_options(voice)))
    if board is None and isinstance(config.board, BoardSettings):
        board = HoloStarReader(config.board.port, socket=config.board.socket)
    registry.add("harness", *_harness_factory(config, board, workers))
    if stt := config.voice.stt:
        from .asr.http import TranscriptionClient

        registry.add("asr", "stt", stt.label, partial(TranscriptionClient, **_options(stt)))
    if isinstance(config.voice.wakeword, WakeEndpoint):
        from .asr.http import WakeClient

        registry.add("wake", "http", "HTTP", partial(WakeClient, **_options(config.voice.wakeword)))
    for name in os.getenv("HOLOSTARK_PLUGINS", "").split(","):
        if name.strip():
            import_module(name.strip()).register(registry)
    preferred = os.getenv("HOLOSTARK_DEFAULT_ASR")
    if select_asr and preferred and registry.describe()["asr"]:
        registry.prefer("asr", preferred)
    return registry
