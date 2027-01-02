"""Model-backed YAML uses the same lifecycle while keeping model inputs and replies local to the run."""

import os
import stat

import pytest

from holostark.agents import AgentState, RunResult, load_agent
from holostark.agents.catalog import discover
from holostark.agents.scaffold import create
from holostark.harness.mask import (
    ApprovalRequired,
    IAgentHarness,
    TextDelta,
    TurnCompleted,
)

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX agent locks")


class FakeHarness(IAgentHarness):
    def __init__(self, events):
        self.events = events
        self.requests = []
        self.closed = self.cancelled = False

    async def stream(self, request):
        self.requests.append(request)
        for event in self.events:
            yield event

    async def close(self):
        self.closed = True

    async def cancel(self):
        self.cancelled = True


def test_model_template_hides_inputs_and_answer_and_reads_file_only_at_run(tmp_path, monkeypatch):
    spec = create(tmp_path, "review", "demo", "Review", "assistant")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["review.md", "review.yaml"]
    assert not list(tmp_path.glob("*.py"))
    role = tmp_path / "review.md"
    role.unlink()
    calls = []
    harness = FakeHarness([TextDelta("private "), TextDelta("answer"), TurnCompleted()])

    def build(settings):
        calls.append(settings.harness.type)
        return harness

    monkeypatch.setattr("holostark.agents.assistant.build_harness", build)
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(tmp_path / "missing.yaml"))
    monkeypatch.setenv("HOLOSTARK_PLUGINS", "missing_plugin")
    events = []
    worker = load_agent(discover(tmp_path)["review"], events.append)
    assert worker.pause() == AgentState.PAUSED
    assert worker.run() == RunResult.BUSY
    assert calls == [] and events == []
    worker.resume()
    role.write_text("private system prompt", encoding="utf-8")
    assert worker.run() == RunResult.OK
    assert calls == ["codex"]
    (request,) = harness.requests
    assert request.spoken is False
    assert request.messages[0] == {"role": "system", "content": "private system prompt"}
    assert request.messages[1]["role"] == "user"
    assert request.messages[1]["content"].startswith("Review this release note")
    assert harness.closed and not harness.cancelled
    output = tmp_path / ".review.result.txt"
    assert output.read_text() == "private answer\n"
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    public = repr(events) + repr(spec.journal())
    assert "private" not in public and "release note" not in public
    assert ".review.result.txt" in events[-1]["note"]


def test_no_overwrites_for_existing_instruction_file(tmp_path):
    role = tmp_path / "review.md"
    role.write_text("personal")
    with pytest.raises(ValueError):
        create(tmp_path, "review", "demo", "Review", "assistant")
    assert role.read_text() == "personal"
    assert not (tmp_path / "review.yaml").exists()


@pytest.mark.parametrize(
    "events",
    [
        [ApprovalRequired()],
        [TextDelta("partial")],
        [TextDelta("x" * 8001), TurnCompleted()],
        [TurnCompleted(), TextDelta("surprise")],
        [TurnCompleted()],
    ],
)
def test_failed_model_turn_cancels_and_preserves_last_good_output(tmp_path, monkeypatch, events):
    spec = create(tmp_path, "review", "demo", "Review", "assistant")
    output = tmp_path / ".review.result.txt"
    output.write_text("previous")
    harness = FakeHarness(events)
    monkeypatch.setattr("holostark.agents.assistant.build_harness", lambda _: harness)
    worker = load_agent(spec)
    assert worker.run() == RunResult.FAILED
    assert output.read_text() == "previous"
    assert harness.closed and harness.cancelled
    assert spec.history()[0]["state"] == "blocked"


@pytest.mark.parametrize(
    "option",
    [
        "entrypoint: missing.py:check",
        "instructions_file: rules.md",
        "settings: {pattern: '*.py'}",
        "paths: {inbox: .}",
        "timeout: 0",
        "llm: {type: openai_compatible}",
    ],
)
def test_reject_ambiguous_model_manifest(tmp_path, option):
    path = tmp_path / "ambiguous.yaml"
    path.write_text(f"harness: {{type: codex}}\ntask: check\ninstructions: private-text\n{option}\n")
    with pytest.raises(ValueError) as error:
        load_agent(path)
    assert "private-text" not in str(error.value)


def test_no_provider_credentials_needed_for_discovery(tmp_path, monkeypatch):
    monkeypatch.delenv("EXAMPLE_TEST_KEY", raising=False)
    path = tmp_path / "private.yaml"
    path.write_text(
        "harness: {type: direct}\nllm:\n  type: openai_compatible\n  base_url: http://127.0.0.1:1/v1\n"
        "  model: offline\n  api_key: '${EXAMPLE_TEST_KEY}'\ntask: private-task\ninstructions: private-text\n"
    )
    worker = load_agent(discover(tmp_path)["private"])
    assert worker.run() == RunResult.FAILED
    assert "environment" in worker.spec.history()[0]["note"]
    assert "EXAMPLE_TEST_KEY" not in str(worker.spec.journal())
