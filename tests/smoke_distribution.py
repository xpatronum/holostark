"""Run with python -I after installing the wheel in a new venv. No provider calls."""

import os
import subprocess
import sysconfig
from importlib.metadata import distribution
from pathlib import Path
from tempfile import TemporaryDirectory


def smoke(root: Path) -> None:
    for key in list(os.environ):
        if key.startswith(("HOLOSTARK_", "DRAMA3_", "LIVE_VOICE_")) or key in {
            "RUN",
            "AGENT_ID",
        }:
            del os.environ[key]
    os.environ["HOLOSTARK_HOME"] = str(root / "state")
    os.environ["HOLOSTARK_MIC"] = "off"

    from fastapi.testclient import TestClient

    from holostark.agents import AgentContext, RunResult, load_agent
    from holostark.app import create_app
    from holostark.launcher import capture, platform

    dist = distribution("holostark")
    assert platform.PROJECT is None, "Install the wheel in a fresh virtual environment"
    assert platform.PACKAGE_ROOT.samefile(dist.locate_file("holostark"))
    assert platform.ROOT == root / "state"
    assert capture.HELPER.is_file()
    assert (platform.PACKAGE_ROOT / "ui/live-status.LICENSE").is_file()
    assert (platform.PACKAGE_ROOT / "asr/live_ui/index.html").is_file()
    assert (platform.PACKAGE_ROOT / "py.typed").is_file()
    assert AgentContext.__module__ == "holostark.agents.context"
    assert not any(str(item).startswith(("src/", "configs/", "agents/")) for item in dist.files)
    scripts = {entry.name: entry for entry in dist.entry_points if entry.group == "console_scripts"}
    for name in ("holostark", "holostark-agent", "holostark-workspace"):
        assert callable(scripts[name].load())

    def cli(*args: str, expected: int = 0, command: str = "holostark-agent") -> str:
        executable = Path(sysconfig.get_path("scripts")) / command
        result = subprocess.run(
            [executable, *args],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        assert result.returncode == expected, result
        return result.stdout

    assert "serve-agent" in cli("--help", command="holostark")
    assert "holostark workspace" in cli("workspace", "--help", command="holostark")
    cli("agent", "new", "analyst", "--template", "events", command="holostark")
    assert "on_task" in cli("agent", "inspect", "analyst", command="holostark")
    cli("pause", "analyst")
    assert "paused" in cli("serve-agent", "analyst", command="holostark", expected=2)
    cli("new", "queue", "--template", "yaml")
    assert "ctx.paths['inbox']: Path" in cli("inspect", "queue")
    (root / "agents/orders.csv").touch()
    assert "pending=1" in cli("run", "--config", "agents/queue.yaml")
    cli("pause", "queue")
    assert "paused" in cli("run", "queue", expected=2)
    cli("resume", "queue")
    assert load_agent(root / "agents/queue.yaml").run() == RunResult.OK
    cli("new", "reviewer", "--template", "assistant")
    assert "codex" in cli("inspect", "reviewer")
    cli("new", "hello")
    assert "Hello from hello" in cli("run", "hello")
    cli("new", "sample", "--template", "telegram")
    assert "mode=sample" in cli("run", "sample")
    with TestClient(create_app(), base_url="http://127.0.0.1:8097") as client:
        for route in ("/", "/profile", "/assets/console.js", "/api/status"):
            assert client.get(route).is_success, route
    assert not (platform.ROOT / ".models").exists()


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        smoke(Path(directory).resolve())
    print("Wheel OK: SDK, CLI, templates, local runs, pause, console and profile")
