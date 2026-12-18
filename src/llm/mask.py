"""The dialogue engine consumes incremental answer text only."""
import abc
from collections.abc import AsyncIterator


class ITextProvider(abc.ABC):
    @abc.abstractmethod
    def stream(self, messages: list[dict[str, str]]) -> AsyncIterator[str]:
        """Yield visible answer deltas. Exclude reasoning, tools and progress."""
