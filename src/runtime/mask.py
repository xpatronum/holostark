"""Lifecycle of a local model server."""
from abc import ABC, abstractmethod


class IRuntime(ABC):
    @abstractmethod
    def start(self) -> None:
        """Ensure the server is ready to receive requests."""

    @abstractmethod
    def serve(self) -> None:
        """Run the server in the foreground until stopped."""

    @abstractmethod
    def close(self) -> None:
        """Stop only a process owned by this runtime."""
