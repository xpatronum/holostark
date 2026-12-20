"""Factory registry. Only trusted server configuration can import plugin modules."""
from collections.abc import Callable
from functools import partial
from importlib import import_module
import os
from pathlib import Path
import re

from src.asr.mask import IRecognitionProvider, IWakeDetector
from src.harness.direct import DirectHarness
from src.harness.mask import IAgentHarness
from src.llm.mask import ILLMProvider
from src.tts.mask import ISpeechProvider
from .board import HoloStarReader, IBoardReader
from .config import Codex, ConsoleConfig, Hermes, OpenAICompatible, load_config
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


def _register_harness(registry: IRegistry, config: ConsoleConfig, board: IBoardReader | None) -> None:
    from src.harness.codex import CodexHarness
    from src.harness.hermes import HermesHarness
    from src.llm.anthropic import AnthropicProvider
    from src.llm.openai_compatible import OpenAICompatibleProvider

    harness = config.harness
    if isinstance(harness, Codex):
        factory = partial(CodexHarness, model=harness.model, effort=harness.effort,
                          web_search=harness.web_search, board=board)
        registry.add("harness", "codex", "Codex CLI", factory)
        return
    endpoint = harness if isinstance(harness, Hermes) else config.llm
    options = endpoint.model_dump(exclude={"type", "api_key"})
    if endpoint.api_key:
        options["api_key"] = endpoint.api_key.get_secret_value()
    if isinstance(endpoint, Hermes):
        registry.add("harness", "hermes", "Hermes Agent", partial(HermesHarness, **options))
    else:
        if isinstance(endpoint, OpenAICompatible):
            provider, label = OpenAICompatibleProvider, "OpenAI compatible"
        else:
            provider, label = AnthropicProvider, "Anthropic"
        registry.add("harness", "direct", f"Direct · {label}", lambda: DirectHarness(provider(**options)))


def build_registry(config: ConsoleConfig | None = None, *, board: IBoardReader | None = None) -> Registry:
    """Composition root. Factories run only when the user selects a provider."""
    from src.asr.live_gigaam import GigaAM
    from src.asr.wakeword import AudioCppWakeDetector
    from src.tts.streaming import Drama3Provider

    registry = Registry(speech_ready=lambda: Drama3Provider().available_by_default())
    config = config or load_config()
    if board is None and config.board:
        board = HoloStarReader(config.board.port)
    _register_harness(registry, config, board)
    # Separate clients share only pre-rendered cues within this console process.
    registry.add("speech", "drama3", f"Drama 3 · {Drama3Provider.voice_id()}", partial(Drama3Provider, clips={}))
    registry.add("asr", "gigaam", "GigaAM v4", GigaAM)
    for name in os.getenv("HOLOSTARK_PLUGINS", "").split(","):
        if name.strip():
            import_module(name.strip()).register(registry)
    if preferred := os.getenv("HOLOSTARK_DEFAULT_ASR"):
        registry.prefer("asr", preferred)
    # An explicitly configured plugin takes precedence over the installed model.
    model = JarvisModel()
    wake = config.microphone.wake_word
    mic = config.microphone
    if mic.active and not registry.describe()["wake"]:
        if wake and model.path.is_file():
            registry.add("wake", "jarvis-v2", "Jarvis v2",
                         lambda: AudioCppWakeDetector(model.verified(), threshold=wake.threshold))
        if micro := mic.micro_wake_word:
            from src.asr.wakeword import MicroWakeDetector
            path = Path(micro.model)
            if not path.is_file():
                raise ValueError("Missing microphone.micro_wake_word.model file")
            registry.add("wake", "micro-wake-word", "microWakeWord",
                         partial(MicroWakeDetector, path, threshold=micro.threshold))
    if mic.active and mic.default_wake:
        registry.prefer("wake", mic.default_wake)
    return registry
