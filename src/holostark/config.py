"""Server-side console settings. Browser input can only select registered IDs."""
import os
from pathlib import Path
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import (BaseModel, ConfigDict, Field, JsonValue, SecretStr, ValidationError,
                      field_validator, model_validator)
import yaml

from src.asr.policy import VoicePolicy
from src.llm.openai_compatible import OpenAICompatibleProvider
from .launcher.platform import ROOT


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True,
                              str_min_length=1, hide_input_in_errors=True, allow_inf_nan=False)


class Endpoint(Settings):
    base_url: str
    api_key: SecretStr | None = None

    @field_validator("base_url")
    @classmethod
    def validate_url(cls, value):
        url = urlsplit(value)
        if (url.scheme not in ("http", "https") or not url.hostname or url.port == 0
                or url.username is not None or url.query or url.fragment
                or re.search(r"[\s\\?#]", value)):
            raise ValueError("use an HTTP(S) base URL without credentials, query or fragment")
        return value.rstrip("/")

    @field_validator("api_key", mode="before")
    @classmethod
    def resolve_key(cls, value):
        if value is None:
            return None
        match = isinstance(value, str) and re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", value)
        if not match:
            raise ValueError("use ${ENV_VAR} or null for api_key")
        key = os.getenv(match[1], "").strip()
        if not key or not key.isascii() or not key.isprintable():
            raise ValueError(f"missing or invalid environment variable {match[1]}")
        return SecretStr(key)


class BoardSettings(Settings):
    type: Literal["holostar"]
    port: int = Field(default=8787, ge=1, le=65535)
    backlog: bool = False


class WakeWord(Settings):
    """Source of the checksum-pinned Jarvis v2 model, or a local copy of that file."""

    source: str = "hf://justatom/holostark-jarvis-v2-gguf"
    threshold: float = Field(default=0.94, gt=0, lt=1)

    @field_validator("source")
    @classmethod
    def validate_source(cls, value: str) -> str:
        if "://" in value and not re.fullmatch(r"hf://[\w-]+/[\w-][\w.-]*", value):
            raise ValueError("expected a local file or hf://owner/repository")
        return value


class MicroWakeWord(Settings):
    """A trusted local streamable TFLite model and adjacent JSON manifest."""

    model: str
    threshold: float | None = Field(default=None, gt=0, lt=1)


class MicrophoneSettings(Settings):
    enabled: bool = True
    auto_setup: bool = True
    wake_word: WakeWord | None = Field(default_factory=WakeWord)
    micro_wake_word: MicroWakeWord | None = None
    default_wake: str | None = None

    @property
    def active(self) -> bool:
        return self.enabled and os.getenv("HOLOSTARK_MIC") != "off"


class Codex(Settings):
    type: Literal["codex"]
    web_search: Literal["disabled", "cached", "live"] = "disabled"
    model: str | None = None
    effort: str | None = None


class Hermes(Endpoint):
    type: Literal["hermes"]
    model: str | None = None
    stop_timeout: float = Field(default=3, gt=0, le=30)


class Direct(Settings):
    type: Literal["direct"]


class Model(Endpoint):
    model: str
    max_tokens: int = Field(default=1024, ge=1)


class OpenAICompatible(Model):
    type: Literal["openai_compatible"]
    extra_body: dict[str, JsonValue] = Field(default_factory=dict)

    @field_validator("extra_body")
    @classmethod
    def check_fields(cls, value):
        if OpenAICompatibleProvider.RESERVED.intersection(value):
            raise ValueError("extra_body cannot override protocol fields or enable tools")
        return value


class Anthropic(Model):
    type: Literal["anthropic"]


class SpeechSettings(Settings):
    wake_reply: str = Field(default="Слушаю, сэр.", max_length=100)
    repeat_wake_reply: str = Field(default="Слушаю.", max_length=100)
    web_reply: str | None = Field(default="Секунду, поищу.", max_length=100)
    board_reply: str | None = Field(default="Проверю доску.", max_length=100)
    waiting_reply: str | None = Field(default="Секунду.", max_length=100)
    waiting_delay: float = Field(default=3, gt=0, le=60)
    preload_cues: bool = True
    cue_timeout: float = Field(default=2, gt=0, le=10)
    queue_size: int = Field(default=24, ge=1, le=128)
    first_timeout: float = Field(default=30, gt=0, le=150)
    chunk_timeout: float = Field(default=10, gt=0, le=90)
    drain_timeout: float = Field(default=120, gt=0, le=600)


class ConsoleConfig(Settings):
    speaker_verification: bool = True
    board: BoardSettings | None = None
    voice: VoicePolicy = Field(default_factory=VoicePolicy)
    speech: SpeechSettings = Field(default_factory=SpeechSettings)
    history_turns: int = Field(default=6, ge=0, le=50)
    harness: Annotated[Codex | Hermes | Direct, Field(discriminator="type")] = Field(
        default_factory=lambda: Codex(type="codex")
    )
    microphone: MicrophoneSettings = Field(default_factory=MicrophoneSettings)
    llm: Annotated[OpenAICompatible | Anthropic, Field(discriminator="type")] | None = None

    @model_validator(mode="before")
    @classmethod
    def migrate_follow_up(cls, value):
        # Accept the previous local console schema without silently overriding
        # an explicit voice policy.
        if not isinstance(value, dict):
            return value
        value = value.copy()
        voice = value.get("voice", {})
        if "follow_up_seconds" in value:
            if not isinstance(voice, dict) or "follow_up_seconds" in voice:
                raise ValueError("specify follow_up_seconds once under voice")
            value["voice"] = {**voice, "follow_up_seconds": value.pop("follow_up_seconds")}
        elif value.get("speaker_verification") is False and isinstance(voice, dict):
            # Never grant a three-minute unnamed window to every nearby voice by default.
            value["voice"] = {"follow_up_seconds": 0, **voice}
        return value

    @model_validator(mode="after")
    def check_pair(self):
        if isinstance(self.harness, Direct) != (self.llm is not None):
            raise ValueError("supply llm only and always for the direct harness")
        return self


class _Loader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep)
        if len(result) != len(node.value):
            raise yaml.YAMLError("duplicate key")
        return result


def default_config(root: Path) -> Path:
    current = root / "configs/console.local.yaml"
    legacy = root / "configs/local.yaml"
    return legacy if not current.is_file() and legacy.is_file() else current


def load_config(path: str | Path | None = None) -> ConsoleConfig:
    path = path or os.getenv("HOLOSTARK_CONFIG")
    if not path:
        path = default_config(ROOT)
        if not path.is_file():
            return ConsoleConfig()
    path = Path(path).expanduser()
    try:
        with path.open("rb") as file:
            data = file.read(65537)
        if len(data) > 65536:
            raise ValueError("Console config exceeds 64 KiB.")
        config = ConsoleConfig.model_validate(yaml.load(data, Loader=_Loader))
        wake = config.microphone.wake_word
        if wake and not wake.source.startswith("hf://"):
            wake.source = str((path.parent / Path(wake.source).expanduser()).resolve())
        micro = config.microphone.micro_wake_word
        if micro:
            micro.model = str((path.parent / Path(micro.model).expanduser()).resolve())
        return config
    except ValidationError as exc:
        # Never echo the source YAML, credentials or arbitrary endpoint parameters.
        error = exc.errors(include_input=False, include_context=False)[0]
        field = ".".join(map(str, error["loc"])) or "config"
        reason = error["msg"] if error["type"] != "union_tag_invalid" else "unknown type"
        raise ValueError(f"Invalid console config ({field}): {reason}") from None
    except (yaml.YAMLError, RecursionError, UnicodeError):
        raise ValueError("Invalid console YAML. Check syntax and duplicate keys.") from None
