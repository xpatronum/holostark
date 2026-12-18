"""Factory registry. Only trusted server configuration can import plugin modules."""
from collections.abc import Callable
from importlib import import_module
import os
import re

from src.asr.mask import IRecognitionProvider
from src.llm.mask import ITextProvider
from src.tts.mask import ISpeechProvider
from .errors import ProviderError
from .mask import IRegistry, Provider


class Registry(IRegistry):
    interfaces = {"text": ITextProvider, "speech": ISpeechProvider, "asr": IRecognitionProvider}

    def __init__(self):
        self._catalog: dict[str, dict[str, tuple[str, Callable[[], Provider]]]] = {
            kind: {} for kind in self.interfaces
        }

    def add(self, kind: str, key: str, label: str, factory: Callable[[], Provider]) -> None:
        if (kind not in self.interfaces or not re.fullmatch(r"[a-z0-9_-]{1,48}", key)
                or key == "off" or key in self._catalog[kind] or not callable(factory)
                or not isinstance(label, str) or not label.strip()):
            raise ValueError(f"Invalid or duplicate provider: {kind}/{key}")
        self._catalog[kind][key] = label, factory

    def describe(self) -> dict[str, dict[str, str]]:
        return {kind: {k: v[0] for k, v in entries.items()} for kind, entries in self._catalog.items()}

    def create(self, kind: str, key: str | None = None) -> Provider:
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


def build_registry() -> Registry:
    """Composition root. Factories run only when the user selects a provider."""
    from src.asr.live_gigaam import GigaAM
    from src.llm.codex import CodexProvider
    from src.tts.streaming import Drama3Provider

    registry = Registry()
    registry.add("text", "codex", "Codex CLI", CodexProvider)
    registry.add("speech", "drama3", f"Drama 3 · {Drama3Provider.voice_id()}", Drama3Provider)
    registry.add("asr", "gigaam", "GigaAM v4", GigaAM)
    for name in os.getenv("HOLOSTARK_PLUGINS", "").split(","):
        if name.strip():
            import_module(name.strip()).register(registry)
    return registry
