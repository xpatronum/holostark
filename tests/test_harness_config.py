"""Public examples, launch path resolution and fail-closed configuration."""
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

from src.harness.codex import CodexHarness
from src.harness.direct import DirectHarness
from src.harness.hermes import HermesHarness
from src.holostark.config import load_config
from src.holostark.launcher import cli, platform
from src.holostark.registry import build_registry
from src.llm.anthropic import AnthropicProvider
from src.llm.openai_compatible import OpenAICompatibleProvider

EXAMPLES = Path(__file__).resolve().parents[1] / "configs"


@pytest.mark.parametrize("name, harness, model", [
    ("codex", CodexHarness, None),
    ("hermes", HermesHarness, None),
    ("local-llm", DirectHarness, OpenAICompatibleProvider),
    ("openai", DirectHarness, OpenAICompatibleProvider),
    ("anthropic", DirectHarness, AnthropicProvider),
])
def test_examples(monkeypatch, name, harness, model):
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "HERMES_API_KEY"):
        monkeypatch.setenv(key, "private-value")
    monkeypatch.delenv("HOLOSTARK_PLUGINS", raising=False)
    config = load_config(EXAMPLES / f"{name}.example.yaml")
    registry = build_registry(config)
    assert config.history_turns == 6
    assert "private-value" not in repr(config)
    assert "private-value" not in str(registry.describe())
    assert list(registry.describe()["text"]) == [config.harness.type]
    first = registry.create("harness")
    assert isinstance(first, harness)
    assert first is not registry.create("harness")
    if model:
        assert isinstance(first.provider, model)
        assert first.provider.api_key == (None if name == "local-llm" else "private-value")


def test_fresh_install_and_example_enable_the_same_contextual_speech(monkeypatch, tmp_path):
    monkeypatch.delenv("HOLOSTARK_CONFIG", raising=False)
    monkeypatch.setattr("src.holostark.config.ROOT", tmp_path)
    defaults = load_config().speech
    assert defaults == load_config(EXAMPLES / "codex.example.yaml").speech
    assert defaults.cue_provider.mode == "same_turn"
    assert defaults.model_cues == {"silence": 40, "neutral": 15, "detail": 20, "joke": 25}
    assert defaults.web_reply is defaults.board_reply is defaults.waiting_reply is None
    assert defaults.waiting_delay == 4.5


def test_old_config_keeps_explicit_local_cues(tmp_path):
    path = tmp_path / "console.yaml"
    path.write_text('speech: {web_reply: "Search.", board_reply: null}')
    settings = load_config(path).speech
    assert settings.model_cues is None
    assert settings.web_reply == "Search."
    assert settings.board_reply is settings.waiting_reply is None


def test_default_and_env(monkeypatch, tmp_path):
    monkeypatch.delenv("HOLOSTARK_CONFIG", raising=False)
    assert isinstance(build_registry().create("harness"), CodexHarness)
    path = tmp_path / "optional.yaml"
    path.write_text("harness: {type: codex, model: test-model, effort: medium}")
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(path))
    harness = build_registry().create("harness")
    assert (harness.model, harness.effort) == ("test-model", "medium")
    monkeypatch.delenv("HERMES_API_KEY", raising=False)
    with pytest.raises(ValueError, match="HERMES_API_KEY"):
        load_config(EXAMPLES / "hermes.example.yaml")


@pytest.mark.parametrize("yaml", [
    "harness: {type: direct}",
    "harness: {type: private-value}",
    "harness: {type: codex, web_search: bogus}",
    "harness: {type: codex}\nboard: {type: holostar, port: -1}",
    "harness: {type: codex}\nboard: {type: holostar, url: https://example.org}",
    "harness: {type: codex}\nspeech: {queue_size: 0}",
    "speech: {model_cues: {joke: 0, silence: 0}}",
    "speech: {model_cues: {unknown: 1}}",
    "speech: {model_cues: {joke: -1}}",
    "speech: {cue_provider: {mode: unsupported}}",
    "speech: {cue_provider: {mode: parallel}}",
    "speech: {cue_provider: {mode: disabled, llm: {}}}",
    "speech: {cue_provider: {mode: same_turn, timeout: 1}}",
    "speech: {cue_provider: {mode: parallel, timeout: 0, llm: {type: anthropic, base_url: http://test, model: m}}}",
    "speech: {model_cues: null, cue_provider: {mode: parallel, llm: {type: anthropic, base_url: http://test, model: m}}}",
    "speech: {cue_provider: {mode: parallel, llm: {type: anthropic, base_url: http://test, model: m, api_key: private-value}}}",
    "speech: {cue_prompts: {detail: ''}}",
    "harness: {type: codex}\nspeech: {chunk_timeout: .inf}",
    "harness: {type: codex}\nspeech: {first_timeout: -1}",
    "harness: {type: codex}\nspeech: {drain_timeout: 0}",
    "harness: {type: codex}\nhistory_turns: -1",
    "harness: {type: codex}\nhistory_turns: true",
    "harness: {type: codex}\nllm: {type: anthropic, model: x, base_url: https://llm/v1}",
    "harness: {type: codex}\nharness: {type: direct}",
    "harness: {type: codex}\ntypo: private-value",
    "harness: {type: hermes, base_url: http://host/v1, stop_timeout: 0}",
    "harness: {type: hermes, base_url: http://user:private-value@host/}",
    "harness: {type: hermes, base_url: http://host/v1?secret=private-value}",
    "harness: {type: hermes, base_url: http://host/v1, api_key: private-value}",
    "harness: {type: direct}\nllm: {type: openai_compatible, base_url: http://host/v1, "
    "model: m, extra_body: {messages: [private-value]}}",
    "harness: !!python/object/apply:os.getenv [private-value]",
    "harness: [private-value",
])
def test_bad_files_never_fall_back_to_default_or_echo_input(monkeypatch, tmp_path, yaml):
    path = tmp_path / "config.yaml"
    path.write_text(yaml)
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(path))
    with pytest.raises(ValueError) as error:
        build_registry()
    assert "private-value" not in str(error.value)


def test_cli_resolves_config_before_chdir(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "ROOT", tmp_path / "workspace")
    monkeypatch.setenv("HOLOSTARK_CONFIG", "missing.yaml")
    monkeypatch.setattr(cli.os, "environ", os.environ.copy())
    monkeypatch.setattr(cli.os, "execv", Mock())
    path = tmp_path / "my server.yaml"
    path.write_text("harness: {type: codex}\nmicrophone: {enabled: false}")
    host = platform.Host("linux", "x86_64")
    cli._run(cli._parser().parse_args(["run", "--config", path.name]), host)
    assert Path.cwd() == cli.ROOT
    assert os.environ["HOLOSTARK_CONFIG"] == str(path)
    with pytest.raises(ValueError, match="only applies to the console"):
        cli._run(cli._parser().parse_args(["run", "lab", "--config", str(path)]), host)


@pytest.mark.parametrize("override", [True, False])
def test_local_console_preferences_respect_explicit_config(monkeypatch, tmp_path, override):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli.os, "environ", os.environ.copy())
    monkeypatch.setattr(cli.os, "execv", Mock())
    monkeypatch.delenv("HOLOSTARK_CONFIG", raising=False)
    local = tmp_path / "configs/console.local.yaml"
    local.parent.mkdir()
    local.write_text("harness: {type: codex, web_search: live}\nboard: {type: holostar}")
    if override:
        monkeypatch.setenv("HOLOSTARK_CONFIG", str(EXAMPLES / "codex.example.yaml"))
    cli._run(cli._parser().parse_args(["run", "--no-mic"]), platform.Host("linux", "x86_64"))
    instance = build_registry().create("harness")
    assert instance.web_search == ("disabled" if override else "live")
    assert (instance.board is None) == override
