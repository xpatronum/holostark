"""Public contract for a function selected by an agent YAML file."""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path


class AgentError(Exception):
    """A fixed, public explanation safe for both the terminal and the board."""


@dataclass(frozen=True)
class AgentContext:
    """HoloStark passes a fresh context as the only argument to check(ctx).

    agent: ID from the YAML filename, without its extension.
    run: Workspace channel from the YAML run field (default "demo").
    directory: Absolute directory containing the YAML, independent of the shell.
    paths: Named Path objects resolved relative to directory.
    settings: Per-run JSON-compatible settings, exactly as defined in the YAML.
    progress: Publish a short public update during this invocation.
    instructions: Text from instructions or instructions_file, otherwise "".
        Python handlers choose how to use it. It is never executed as code.
    """

    agent: str
    run: str
    directory: Path = field(repr=False)
    paths: dict[str, Path] = field(repr=False)
    settings: dict[str, object] = field(repr=False)
    progress: Callable[[str], None] = field(repr=False)
    instructions: str = field(default="", repr=False)
