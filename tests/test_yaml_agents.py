"""Public Python, CLI and local agent discovery must agree on one YAML binding."""

import json
import os
import subprocess
import sys

import pytest

from holostark.agents import AgentState, RunResult, load_agent
from holostark.agents.catalog import AgentSpec, discover
from holostark.agents.scaffold import create

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX agent locks")


@pytest.fixture
def job(tmp_path):
    root = tmp_path / "my agents"
    root.mkdir()
    (root / "inbox").mkdir()
    (root / "inbox" / "build.job").write_text("private-input")
    (root / "lib").mkdir()
    (root / "lib" / "count.py").write_text(
        "def count(path, pattern): return sum(f.is_file() for f in path.glob(pattern))\n"
    )
    (root / "lib" / "worker.py").write_text(
        "from .count import count\n"
        "def inspect_jobs(ctx):\n"
        "    ctx.progress('Reading queue')\n"
        "    size = count(ctx.paths['inbox'], ctx.settings['pattern'])\n"
        "    return f'{ctx.agent}: pending={size}'\n"
    )
    path = root / "queue.yaml"
    path.write_text(
        "run: ops\ntitle: Build queue\nentrypoint: ./lib/worker.py:inspect_jobs\n"
        "paths:\n  inbox: ./inbox\nsettings:\n  pattern: '*.job'\n  private: example-secret\n"
    )
    return path


def test_yaml_is_one_agent_across_python_and_discovery(job, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    events = []
    worker = load_agent(job, events.append)
    assert worker.spec == discover(job.parent)["queue"]
    assert worker.run() == RunResult.OK
    assert [row["state"] for row in events] == ["working", "working", "done"]
    assert events[-1]["note"] == "queue: pending=1"
    assert (events[0]["run"], events[0]["agent"], events[0]["title"]) == (
        "ops",
        "queue",
        "Build queue",
    )
    assert events[-1]["if_invocation"] == events[0]["delivery_id"]
    assert "example-secret" not in repr(worker.spec) + json.dumps(events) + str(worker.spec.journal())
    assert "private-input" not in json.dumps(events)
    assert worker.spec.history()[0]["note"] == "queue: pending=1"


def test_named_and_explicit_runs_share_pause_and_history(job, tmp_path):
    env = {k: v for k, v in os.environ.items() if k not in ("AGENT_ID", "RUN")}
    env["HOLOSTARK_AGENTS_DIR"] = str(job.parent)

    def cli(*args, expected=0):
        result = subprocess.run(
            [sys.executable, "-IB", "-m", "holostark.agents", *args],
            env=env,
            cwd=tmp_path,
            capture_output=True,
            timeout=10,
            text=True,
            check=False,
        )
        assert result.returncode == expected, result
        return result.stdout + result.stderr

    assert "queue\tops\tenabled\tBuild queue" in cli("list")
    assert "queue: pending=1" in cli("run", "--config", str(job.relative_to(tmp_path)))
    assert "queue: pending=1" in cli("status", "queue")
    assert "paused" in cli("pause", "--config", str(job))
    assert "paused" in cli("run", "queue", expected=2)
    assert load_agent(str(job)).run() == RunResult.BUSY
    assert "enabled" in cli("resume", "queue")
    assert "queue: pending=1" in cli("run", "queue")
    assert len(AgentSpec.load(job.parent, "queue").journal()[1]) == 2
    cli("run", "queue", "--config", str(job), expected=2)


def test_separate_instances_can_share_code_without_sharing_state(job):
    second = job.with_name("review.yaml")
    second.write_text(job.read_text().replace("Build queue", "Review").replace("*.job", "*.todo"))
    a, b = load_agent(job), load_agent(second)
    with a.spec.claim() as acquired:
        assert acquired and load_agent(job).run() == RunResult.BUSY
        assert b.run() == RunResult.OK
    assert a.pause() == AgentState.PAUSED
    assert b.status() == AgentState.ENABLED
    assert a.spec.history() == []
    assert b.spec.history()[0]["note"] == "review: pending=0"


def test_loading_yaml_never_executes_code_when_paused_or_changed(job):
    marker = job.parent / "lib/side-effect"
    (job.parent / "lib/worker.py").write_text(
        "from pathlib import Path\nPath(__file__).with_name('side-effect').touch()\n"
        "def inspect_jobs(ctx): return 'ran'\n"
    )
    spec = discover(job.parent)["queue"]
    instance = load_agent(spec)
    assert instance.pause() == AgentState.PAUSED
    assert instance.run() == RunResult.BUSY
    assert instance.resume() == AgentState.ENABLED
    job.write_text(job.read_text().replace("*.job", "*.txt"))
    assert instance.status() == AgentState.UNAVAILABLE
    with pytest.raises(ValueError):
        instance.run()
    assert not marker.exists()


@pytest.mark.parametrize(
    "bad",
    [
        "command: ['sh', '-c', 'echo example-secret']",
        "entrypoint: worker.py:main\nentrypoint: other.py:main",
        "entrypoint: worker.py:main\nsettings: {x: 0, x: 1}",
        "entrypoint: worker.py:main\npaths: {data: 3}",
        "entrypoint: worker.py:main\nsettings: !!python/object:example-secret {}",
        "entrypoint: worker.py:main\nsettings: {field: !!bool example-secret}",
        "entrypoint: worker.py:main\nsettings: {field: !!timestamp example-secret}",
        "entrypoint: worker.py:main\nsettings: &a [*a]",
        "entrypoint: worker.py:main\nsettings: {x: .inf}",
        "entrypoint: worker.py:main\nsettings: {x: 'example-secret'}\nunknown: true",
        "entrypoint: shell.sh:main",
        "entrypoint: worker.py:os.system",
        "entrypoint: worker.py:main\nrun: '../unsafe'",
        "entrypoint: worker.py:main\ntitle: ''",
        "entrypoint: worker.py:main\n# " + "x" * 65536,
    ],
    ids=lambda s: s.splitlines()[0][:45],
)
def test_bad_manifest_is_data_only_with_no_input_echo(job, bad):
    job.write_text(bad)
    with pytest.raises(ValueError) as error:
        load_agent(job)
    assert "example-secret" not in str(error.value)
    assert not list(job.parent.glob(".*history*"))


def test_mixed_catalog_rejects_ambiguous_names_and_links(job):
    legacy = create(job.parent, "legacy", "demo", "Legacy", "basic")
    assert set(discover(job.parent)) == {"legacy", "queue"}
    assert load_agent(legacy).run() == RunResult.OK
    with pytest.raises(ValueError):
        create(job.parent, "queue", "other", "Other title", "basic")
    assert not (job.parent / "queue").exists()
    alias = job.with_name("alias.yaml")
    alias.symlink_to(job)
    with pytest.raises(ValueError):
        load_agent(alias)
    alias.unlink()
    job.with_name("legacy.yaml").write_text(job.read_text())
    with pytest.raises(ValueError):
        discover(job.parent)
    assert legacy.status() == AgentState.UNAVAILABLE


def test_bad_python_handler_has_sanitized_failure(job):
    (job.parent / "lib/worker.py").write_text("raise RuntimeError('example-secret')")
    worker = load_agent(job)
    assert worker.run() == RunResult.FAILED
    assert worker.spec.history()[0]["state"] == "blocked"
    assert "example-secret" not in str(worker.spec.journal())


def test_yaml_template_generates_a_working_pair_and_refuses_overwrites(tmp_path):
    root = tmp_path / "agents"
    spec = create(root, "queue", "ops", "Job queue", "yaml")
    assert sorted(p.name for p in root.iterdir()) == ["queue.py", "queue.yaml"]
    (root / "orders.csv").touch()
    assert load_agent(spec.manifest).run() == RunResult.OK
    assert spec.history()[0]["note"] == "pending=1"
    with pytest.raises(ValueError):
        create(root, "queue", "ops", "Anything", "yaml")
    original = root / "other.py"
    original.write_text("owner data")
    with pytest.raises(ValueError):
        create(root, "other", "ops", "Something", "yaml")
    assert original.read_text() == "owner data"
    assert not (root / "other.yaml").exists()
    (root / "reserved.yaml").mkdir()
    with pytest.raises(ValueError):
        create(root, "reserved", "ops", "Reserved", "yaml")
    assert not (root / "reserved.py").exists()
    assert (root / "reserved.yaml").is_dir()


def test_each_manifest_gets_its_own_relative_modules(job):
    (job.parent / "lib/state.py").write_text("owners = []\n")
    (job.parent / "lib/worker.py").write_text(
        "from .state import owners\n"
        "def inspect_jobs(ctx):\n"
        "    owners.append(ctx.agent)\n"
        "    return ','.join(owners)\n"
    )
    other = job.with_name("review.yml")
    other.write_text(job.read_text().replace("Build queue", "Review"))
    for path in (job, other):
        agent = load_agent(path)
        assert agent.run() == RunResult.OK
        assert agent.spec.history()[0]["note"] == path.stem


def test_retired_progress_cannot_write_into_the_next_pass(job, monkeypatch):
    from types import SimpleNamespace

    from holostark.agents import runtime

    completed = []

    def inspect_jobs(ctx):
        if completed:
            with pytest.raises(ValueError, match="execution"):
                completed[0]("outdated note")
        completed.append(ctx.progress)
        return "ok"

    monkeypatch.setattr(runtime, "_module", lambda *args: SimpleNamespace(inspect_jobs=inspect_jobs))
    worker = load_agent(job)
    assert worker.run() == RunResult.OK
    assert worker.run() == RunResult.OK
    assert "outdated note" not in str(worker.spec.journal())


def test_duplicate_display_names_and_changed_board_binding_are_rejected(job):
    from holostark.controls import LocalControl

    other = job.parent / "review.yaml"
    other.write_text(job.read_text())
    with pytest.raises(ValueError, match="unique"):
        discover(job.parent)
    other.unlink()
    spec = AgentSpec.from_file(job)
    control = LocalControl(spec, None)
    job.write_text(job.read_text().replace("*.job", "*.todo"))
    result = subprocess.run(
        control.process.config.command,
        capture_output=True,
        timeout=10,
        text=True,
        check=False,
        env={**os.environ, "RUN": spec.run, "AGENT_ID": spec.agent},
    )
    assert result.returncode == 2 and "manifest changed" in result.stderr
    assert not list(job.parent.glob(".*history*"))


@pytest.mark.parametrize("fails", [False, True])
def test_manifest_edit_during_pass_preserves_terminal_event_and_invalidates_next_run(job, fails):
    events = []
    worker = load_agent(job, events.append)
    (job.parent / "lib/worker.py").write_text(
        "def inspect_jobs(ctx):\n"
        "    ctx.progress('Reading queue')\n"
        "    path = ctx.directory / 'queue.yaml'\n"
        "    path.write_text(path.read_text() + '# edited while running\\n')\n"
        + ("    raise RuntimeError('private')\n" if fails else "    return 'Finished'\n")
    )
    assert worker.run() == (RunResult.FAILED if fails else RunResult.OK)
    assert events[-1]["state"] == ("blocked" if fails else "done")
    assert events[-1]["if_invocation"] == events[0]["delivery_id"]
    assert load_agent(job).spec.history()[0]["state"] == events[-1]["state"]
    with pytest.raises(ValueError, match="manifest changed"):
        worker.run()
    assert len(events) == 3


@pytest.mark.parametrize("failure", ["asyncio.CancelledError()", "SystemExit(0)", "SystemExit('private')"])
def test_handler_exit_closes_run_without_success_or_leaking_details(job, failure):
    (job.parent / "lib/worker.py").write_text(
        f"import asyncio\nasync def inspect_jobs(ctx):\n    raise {failure}\n"
    )
    result = subprocess.run(
        [sys.executable, "-IB", "-m", "holostark.agents", "run", "--config", str(job)],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == RunResult.FAILED
    assert "stopped" in result.stdout
    assert not result.stderr and "private" not in result.stdout
    assert load_agent(job).spec.history()[0]["state"] == "stopped"


def test_function_can_be_async_and_has_clean_settings_on_each_run(job):
    (job.parent / "lib/worker.py").write_text(
        "import asyncio\n"
        "async def inspect_jobs(ctx):\n"
        "    await asyncio.sleep(0)\n"
        "    return ctx.settings.pop('pattern')\n"
    )
    worker = load_agent(job)
    for _ in range(2):
        assert worker.run() == RunResult.OK
        assert worker.spec.history()[0]["note"] == "*.job"


def test_inspect_names_context_keys_without_imports_or_private_values(job, tmp_path):
    (job.parent / "lib/worker.py").write_text("raise RuntimeError('must not import')")
    job.write_text(job.read_text() + "instructions: 'keep-this-private'\n")
    output = subprocess.check_output(
        [
            sys.executable,
            "-IB",
            "-m",
            "holostark.agents",
            "inspect",
            "--config",
            str(job),
        ],
        cwd=tmp_path,
        text=True,
        timeout=10,
    )
    assert "inspect_jobs(ctx: AgentContext)" in output
    assert "ctx.paths['inbox']: Path" in output
    assert "ctx.settings['pattern']: str" in output
    assert "ctx.instructions: str (inline)" in output
    assert all(value not in output for value in ("example-secret", "keep-this-private", "*.job"))
    assert not list(job.parent.glob(".*history*"))


@pytest.mark.parametrize("external", [False, True])
def test_context_is_typed_fresh_and_has_custom_instructions(job, monkeypatch, tmp_path, external):
    monkeypatch.chdir(tmp_path)
    role = job.parent / "rules.md"
    role.write_text("private instruction", encoding="utf-8")
    option = "instructions_file: ./rules.md" if external else "instructions: private instruction"
    job.write_text(job.read_text() + option + "\n")
    (job.parent / "lib/worker.py").write_text(
        "from holostark.agents import AgentContext\n"
        "async def inspect_jobs(ctx: AgentContext):\n"
        "    assert isinstance(ctx, AgentContext) and str(ctx.directory) not in repr(ctx)\n"
        "    assert ctx.directory == ctx.paths['inbox'].parent\n"
        "    assert ctx.agent == 'queue' and ctx.run == 'ops'\n"
        "    assert ctx.settings.pop('pattern') == '*.job'\n"
        "    assert ctx.instructions not in repr(ctx) and 'example-secret' not in repr(ctx)\n"
        "    return 'first' if ctx.instructions == 'private instruction' else 'second'\n"
    )
    agent = load_agent(job)
    assert agent.run() == RunResult.OK
    assert agent.spec.history()[0]["note"] == "first"
    role.write_text("updated private instruction", encoding="utf-8")
    assert agent.run() == RunResult.OK
    assert agent.spec.history()[0]["note"] == ("second" if external else "first")
    assert "private" not in repr(agent.spec.journal())


@pytest.mark.parametrize("invalid", ["missing", "link", "large", "empty", "binary"])
def test_unreadable_instructions_block_before_python_import(job, invalid):
    role = job.parent / "secret-path.md"
    if invalid == "link":
        role.symlink_to(job)
    elif invalid == "large":
        role.write_bytes(b"a" * 65537)
    elif invalid == "empty":
        role.write_text(" \n")
    elif invalid == "binary":
        role.write_bytes(b"\xff")
    (job.parent / "lib/worker.py").write_text(
        "from pathlib import Path\nPath(__file__).with_suffix('.ran').touch()"
    )
    job.write_text(job.read_text() + "instructions_file: secret-path.md\n")
    agent = load_agent(job)
    assert agent.run() == RunResult.FAILED
    assert not (job.parent / "lib/worker.ran").exists()
    assert "instructions_file" in agent.spec.history()[0]["note"]
    assert "secret-path" not in str(agent.spec.journal())
