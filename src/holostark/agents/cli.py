"""Commands for trusted local agents. The standalone hook never imports this module."""

from __future__ import annotations

import argparse
import os
import shlex
import signal
import time
from pathlib import Path

from ..agent import AgentState, RunResult
from ..launcher.platform import PROJECT
from .catalog import AgentSpec, discover, identifier
from .runtime import load_agent
from .scaffold import TEMPLATE_NAMES, create


def commands(parsers):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--directory",
        type=Path,
        default=os.getenv("HOLOSTARK_AGENTS_DIR") or "agents",
        help="Trusted agents directory (default ./agents or HOLOSTARK_AGENTS_DIR)",
    )
    for action, description in (
        ("new", "Create a local agent"),
        ("inspect", "Show the handler and context keys without running the agent"),
        ("list", "Show local agents without importing them"),
        ("status", "Read the local lifecycle and latest result"),
        ("run", "Run a trusted local agent"),
        ("pause", "Prevent new passes, letting active work finish"),
        ("resume", "Allow future passes without starting work"),
        ("board", "Open a local agent dashboard without a database"),
    ):
        parser = parsers.add_parser(action, parents=[common], help=description)
        parser.set_defaults(local_command=True)
        if action in ("run", "status", "pause", "resume", "inspect"):
            target = parser.add_mutually_exclusive_group(required=True)
            target.add_argument("name", type=identifier, nargs="?")
            target.add_argument("--config", type=Path, help="Path to a trusted YAML agent")
        if action == "new":
            parser.add_argument("name", type=identifier)
            parser.add_argument(
                "--template",
                choices=TEMPLATE_NAMES,
                default="basic",
                help="basic: Python class (default), yaml: Python function, "
                "assistant: model with a Markdown role, "
                "telegram: local sample posts",
            )
            parser.add_argument("--run", default=os.getenv("HOLOSTARK_RUN") or "demo", type=identifier)
            parser.add_argument("--title")
        if action == "run":
            parser.add_argument("--expect-revision", help=argparse.SUPPRESS)
            parser.add_argument(
                "--publish",
                action="store_true",
                help="Publish status to the workspace and enable messages and tasks for Python handlers",
            )
            parser.add_argument(
                "--every",
                type=int,
                help="Repeat in this terminal after N seconds (minimum 5)",
            )
        if action == "board":
            parser.add_argument("--port", type=int, default=8097)


def dispatch(args, outbox) -> int:
    root = args.directory.expanduser().resolve()
    if args.action == "new":
        spec = create(root, args.name, args.run, args.title or args.name, args.template)
        if spec.yaml_path:
            suffix = ".md" if args.template == "assistant" else ".py"
            print(f"Created {spec.manifest} and {root / (spec.agent + suffix)}")
            if args.template == "assistant":
                print("Edit your instructions and task first. Running this example uses the configured model.")
        else:
            print(f"Created {spec.directory / 'agent.py'}")
        if args.template == "telegram":
            print("Sample posts only. Configure channels.json before using a dedicated bot.")
        command = ["holostark-agent", "run", args.name]
        if PROJECT is not None and Path.cwd() == PROJECT and (PROJECT / "uv.lock").is_file():
            command[:0] = ["uv", "run", "--locked"]
        if args.directory != Path("agents"):
            command.extend(["--directory", str(root)])
        print(f"Next: {shlex.join(command)}")
        return 0
    if args.action == "board":
        if not 1 <= args.port <= 65535:
            raise ValueError("Use a port between 1 and 65535")
        from ..local_board import serve

        serve(root, args.port)
        return 0
    if args.action == "list":
        specs = discover(root)
        for spec in specs.values():
            print(spec.agent, spec.run, spec.status().value, spec.title, sep="\t")
        if not specs:
            print("No agents yet. Try holostark-agent new hello")
        return 0
    spec = AgentSpec.from_file(args.config) if args.config else AgentSpec.load(root, args.name)
    if args.action == "inspect":
        describe(spec)
        return 0
    if args.action == "run":
        if args.expect_revision is not None and args.expect_revision != spec.revision:
            raise ValueError("Agent manifest changed. Reload the configured controls.")
        if (os.getenv("RUN", spec.run), os.getenv("AGENT_ID", spec.agent)) != (
            spec.run,
            spec.agent,
        ):
            raise ValueError("Agent identity changed. Reload the configured controls.")
        if args.every is not None and not 5 <= args.every <= 86400:
            raise ValueError("Choose --every between 5 and 86400 seconds")
        signal.signal(signal.SIGTERM, signal.default_int_handler)
        return run(spec, outbox if args.publish else None, args.every)
    if args.action == "pause":
        state = spec.pause()
    elif args.action == "resume":
        state = spec.resume()
    else:
        state = spec.status()
    print(f"{spec.run} / {spec.agent} · {state.value}")
    if args.action == "status" and (events := spec.history()):
        last = events[0]
        print(f"{last['state']} · {last['note']}")
    return 0


def describe(spec: AgentSpec) -> None:
    """Expose the binding locally, never the values or the private instruction text."""
    print(f"{spec.run} / {spec.agent} · {spec.manifest}")
    if not spec.yaml_path:
        print("agent.py · Agent(LocalAgent).check(self) -> str")
        return
    from .manifest import AgentManifest, AssistantManifest

    config, _ = AgentManifest.read(spec.manifest)
    source = "empty"
    if config.instructions_file:
        source = "file"
    elif config.instructions:
        source = "inline"
    if isinstance(config, AssistantManifest):
        print(f"Model · {config.harness['type']} · instructions: {source}")
        print(f"Reply · {spec.state_file('result.txt')}")
        return
    symbol = config.entrypoint.rsplit(":", 1)[1]
    print(f"{config.entrypoint!r} · {symbol}(ctx: AgentContext) -> str")
    print(f"ctx.agent = {spec.agent!r} · ctx.run = {spec.run!r}")
    print(f"ctx.directory = {spec.directory}")
    for key in config.paths:
        print(f"ctx.paths[{key!r}]: Path")
    for key, value in config.settings.items():
        print(f"ctx.settings[{key!r}]: {type(value).__name__}")
    print(f"ctx.instructions: str ({source})")
    print("ctx.progress(note: str) · public event")
    print("With --publish · await ctx.messages(), ctx.send(to, text), ctx.delegate(agent, task)")
    print("Assigned work · await ctx.tasks.pending(), ctx.tasks.claim(id), ctx.tasks.done(id, result)")


def run(spec: AgentSpec, outbox, every: int | None) -> int:
    def publish(event):
        print(
            f"{spec.run} / {spec.agent} · {event['state']} · {event['note']}",
            flush=True,
        )
        if outbox:
            outbox.send(event)

    agent = None
    workspace = None
    if outbox:
        from .workspace import local_workspace

        workspace = local_workspace()
        print("Workspace delivery enabled. Events queue locally until the workspace is available.")
    try:
        while True:
            state = spec.status()
            if state == AgentState.UNAVAILABLE:
                raise ValueError("Agent directory is unavailable")
            if state == AgentState.ENABLED:
                if agent is None:
                    agent = load_agent(spec, publish, workspace=workspace)
                result = agent.run()
            else:
                result = RunResult.BUSY
            if result == RunResult.BUSY:
                print(f"Skipped · {spec.status().value}", flush=True)
            if every is None or result == RunResult.FAILED:
                return int(result)
            time.sleep(every)
    except KeyboardInterrupt:
        return 130
