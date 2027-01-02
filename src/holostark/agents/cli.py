"""Commands for trusted Python agents. The standalone hook never imports this module."""

from __future__ import annotations

import argparse
import os
import shlex
import signal
import time
from pathlib import Path

from ..launcher.platform import PROJECT
from ..agent import AgentState, RunResult
from .catalog import AgentSpec, create, discover, identifier
from .runtime import load_agent


def commands(parsers):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--directory",
        type=Path,
        default=os.getenv("HOLOSTARK_AGENTS_DIR") or "agents",
        help="Trusted agents directory (default ./agents or HOLOSTARK_AGENTS_DIR)",
    )
    for action, description in (
        ("new", "Create a local Python agent"),
        ("list", "Show local agents without importing them"),
        ("status", "Read the local lifecycle and latest result"),
        ("run", "Run a trusted local agent"),
        ("pause", "Prevent new passes, letting active work finish"),
        ("resume", "Allow future passes without starting work"),
        ("board", "Open a local agent dashboard without a database"),
    ):
        parser = parsers.add_parser(action, parents=[common], help=description)
        parser.set_defaults(local_command=True)
        if action not in ("list", "board"):
            parser.add_argument("name", type=identifier)
        if action == "new":
            parser.add_argument("--template", choices=("basic", "telegram"), default="basic")
            parser.add_argument("--run", default=os.getenv("HOLOSTARK_RUN") or "demo", type=identifier)
            parser.add_argument("--title")
        if action == "run":
            parser.add_argument(
                "--publish", action="store_true", help="Also queue public results for the workspace socket"
            )
            parser.add_argument(
                "--every", type=int, help="Repeat in this terminal after N seconds (minimum 5)"
            )
        if action == "board":
            parser.add_argument("--port", type=int, default=8097)


def dispatch(args, outbox) -> int:
    root = args.directory.expanduser().resolve()
    if args.action == "new":
        spec = create(root, args.name, args.run, args.title or args.name, args.template)
        print(f"Created {spec.directory / 'agent.py'}")
        if args.template == "telegram":
            print("Sample posts only. Configure channels.json before using a dedicated bot.")
        command = ["holostark-agent", "run", args.name]
        if Path.cwd() == PROJECT and (PROJECT / "uv.lock").is_file():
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
    spec = AgentSpec.load(root, args.name)
    if args.action == "run":
        if (os.getenv("RUN", spec.run), os.getenv("AGENT_ID", spec.agent)) != (spec.run, spec.agent):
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


def run(spec: AgentSpec, outbox, every: int | None) -> int:
    def publish(event):
        print(f"{spec.run} / {spec.agent} · {event['state']} · {event['note']}", flush=True)
        if outbox:
            outbox.send(event)

    agent = None
    if outbox:
        print("Workspace delivery enabled. Events queue locally until the workspace is available.")
    try:
        while True:
            state = spec.status()
            if state == AgentState.UNAVAILABLE:
                raise ValueError("Agent directory is unavailable")
            if state == AgentState.ENABLED:
                if agent is None:
                    agent = load_agent(spec, publish)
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
