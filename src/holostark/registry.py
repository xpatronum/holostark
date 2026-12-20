"""Factory registry. Only trusted server configuration can import plugin modules."""
from collections.abc import Callable
from functools import partial
from importlib import import_module
import os
import re

from src.asr.mask import IRecognitionProvider, IWakeDetector
from src.harness.direct import DirectHarness
from src.harness.mask import IAgentHarness
from src.llm.mask import ILLMProvider
from src.tts.mask import ISpeechProvider
from .config import Codex, ConsoleConfig, Hermes, OpenAICompatible, load_config
from .errors import ProviderError
from .launcher.models import JarvisModel
from .mask import IRegistry, Provider


class Registry(IRegistry):
    # Keep one assistant selector for existing clients and text plugins.
    interfaces = {"text": (ILLMProvider, IAgentHarness), "speech": ISpeechProvider,
                  "asr": IRecognitionProvider, "wake": IWakeDetector}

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


def _register_harness(registry: IRegistry, config: ConsoleConfig) -> None:
    from src.harness.codex import CodexHarness
    from src.harness.hermes import HermesHarness
    from src.llm.anthropic import AnthropicProvider
    from src.llm.openai_compatible import OpenAICompatibleProvider

    harness = config.harness
    if isinstance(harness, Codex):
        factory = partial(CodexHarness, model=harness.model, effort=harness.effort)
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


def build_registry(config: ConsoleConfig | None = None) -> Registry:
    """Composition root. Factories run only when the user selects a provider."""
    from src.asr.live_gigaam import GigaAM
    from src.asr.wakeword import AudioCppWakeDetector
    from src.tts.streaming import Drama3Provider

    registry = Registry()
    config = config or load_config()
    _register_harness(registry, config)
    registry.add("speech", "drama3", f"Drama 3 · {Drama3Provider.voice_id()}", Drama3Provider)
    registry.add("asr", "gigaam", "GigaAM v4", GigaAM)
    for name in os.getenv("HOLOSTARK_PLUGINS", "").split(","):
        if name.strip():
            import_module(name.strip()).register(registry)
    # An explicitly configured plugin takes precedence over the installed model.
    model = JarvisModel()
    wake = config.microphone.wake_word
    if config.microphone.active and wake and model.path.is_file() and not registry.describe()["wake"]:
        registry.add("wake", "jarvis-v2", "Jarvis v2",
                     lambda: AudioCppWakeDetector(model.verified(), threshold=wake.threshold))
    return registry
