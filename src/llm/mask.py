"""The wire protocol for inference is independent of the agent runtime."""
import abc
from collections.abc import AsyncIterator


class ILLMProvider(abc.ABC):
    @abc.abstractmethod
    def stream(self, messages: list[dict[str, str]]) -> AsyncIterator[str]:
        """Yield visible answer deltas. Exclude reasoning, tools and progress."""


# Existing third-party text providers remain valid direct model adapters.
ITextProvider = ILLMProvider
