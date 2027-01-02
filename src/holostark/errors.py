class AgentError(Exception):
    """A fixed, public explanation safe for both the terminal and the board."""


class ProviderError(Exception):
    """A user-safe explanation. Never include request bodies or secrets."""


class Conflict(ProviderError):
    """The requested change no longer matches the board."""
