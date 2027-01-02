"""Read local YAML without importing the handler, opening inputs or contacting a model."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from typing import Self

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    ValidationError,
    model_validator,
)

from ..errors import AgentError
from .files import read_bytes


class _Loader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent) or self.peek_event().tag is not None:
            raise yaml.YAMLError("aliases and explicit tags are not supported")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep)
        if len(result) != len(node.value):
            raise yaml.YAMLError("duplicate key")
        return result


class AgentManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True, allow_inf_nan=False)

    run: str = "demo"
    title: str = Field(min_length=1)
    instructions: str | None = Field(default=None, repr=False)
    instructions_file: str | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def check_instructions(self) -> Self:
        if self.instructions is not None and self.instructions_file is not None:
            raise ValueError("choose instructions or instructions_file")
        for value in (self.instructions, self.instructions_file):
            if value is not None and (not value.strip() or "\0" in value):
                raise ValueError("expected non-empty text")
        return self

    def read_instructions(self, directory: Path) -> str:
        """Read only after claiming this run, before importing any user code."""
        if self.instructions_file is None:
            return self.instructions or ""
        try:
            path = directory / Path(self.instructions_file).expanduser()
            text = read_bytes(path).decode("utf-8-sig")
            if text.strip() and "\0" not in text:
                return text
        except (OSError, RuntimeError, ValueError):
            pass
        raise AgentError("Check instructions_file. Use a regular non-empty UTF-8 file up to 64 KiB.")

    @staticmethod
    def read(path: Path) -> tuple[PythonManifest | AssistantManifest, str]:
        raw = read_bytes(path)
        try:
            data = yaml.load(raw, Loader=_Loader)
            if not isinstance(data, dict):
                raise TypeError
            data.setdefault("title", path.stem)
            model = PythonManifest
            if "harness" in data:
                model = AssistantManifest
            elif "triggers" in data:
                model = EventManifest
            config = model.model_validate(data)
        except ValidationError as exc:
            # Validation errors can contain credentials, user text and private paths.
            where = exc.errors(include_input=False, include_context=False)[0]["loc"]
            field = where[0] if where and where[0] in model.model_fields else "agent fields"
            raise ValueError(f"Invalid {path.name} ({field}). Check the agent manifest.") from None
        except (yaml.YAMLError, TypeError, ValueError, RecursionError, OverflowError):
            raise ValueError(f"Invalid {path.name}. Check YAML, duplicate keys, aliases and tags.") from None
        return config, sha256(raw).hexdigest()


class PythonManifest(AgentManifest):
    entrypoint: str
    paths: dict[str, str] = Field(default_factory=dict, repr=False)
    settings: dict[str, JsonValue] = Field(default_factory=dict, repr=False)

    @model_validator(mode="after")
    def check_handler(self) -> Self:
        file, _, symbol = self.entrypoint.rpartition(":")
        if not file.endswith(".py") or not symbol.isidentifier() or "\0" in file:
            raise ValueError("expected worker.py:check")
        if any(not name.strip() or not value.strip() or "\0" in value for name, value in self.paths.items()):
            raise ValueError("expected named paths")
        return self

    def target(self, directory: Path) -> tuple[Path, str]:
        file, _, symbol = self.entrypoint.rpartition(":")
        return directory / Path(file).expanduser(), symbol

    def resolve_paths(self, directory: Path) -> dict[str, Path]:
        return {key: (directory / Path(value).expanduser()).resolve() for key, value in self.paths.items()}


class Triggers(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True, frozen=True)

    messages: bool = False
    tasks: bool = False
    schedule: str | None = Field(default=None, pattern=r"^[1-9][0-9]{0,6}[smhd]$")

    @property
    def workspace(self) -> bool:
        return self.messages or self.tasks

    @property
    def seconds(self) -> int | None:
        if self.schedule is None:
            return None
        scale = {"s": 1, "m": 60, "h": 3600, "d": 86400}
        return int(self.schedule[:-1]) * scale[self.schedule[-1]]

    @model_validator(mode="after")
    def check_enabled(self) -> Self:
        if not self.workspace and not self.schedule:
            raise ValueError("enable messages, tasks or schedule")
        return self


class EventManifest(PythonManifest):
    triggers: Triggers


class AssistantManifest(AgentManifest):
    """The provider itself is validated at run time, including environment secrets."""

    harness: dict[str, JsonValue] = Field(repr=False)
    llm: dict[str, JsonValue] | None = Field(default=None, repr=False)
    task: str = Field(repr=False)
    timeout: int = Field(default=120, ge=1, le=3600)

    @model_validator(mode="after")
    def check_request(self) -> Self:
        if not (self.instructions or self.instructions_file) or not self.task.strip() or "\0" in self.task:
            raise ValueError("supply instructions and a task")
        kind = self.harness.get("type")
        if kind not in ("codex", "hermes", "direct") or (kind == "direct") != (self.llm is not None):
            raise ValueError("choose a configured harness")
        return self
