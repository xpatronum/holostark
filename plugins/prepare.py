"""Build a personal Codex marketplace with a local Python command and console port."""

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARKET = Path(".agents/plugins/marketplace.json")
PLUGIN = Path("plugins/holostark")
DEFAULT = Path.home() / ".local/share/holostark/codex-marketplace"


def prepare(target, port):
    target = target.expanduser().absolute()
    marker = target / ".holostark-marketplace"
    if target.exists() and any(target.iterdir()) and not marker.is_file():
        raise ValueError(
            f"Choose an empty directory or an existing HoloStark marketplace: {target}"
        )
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    marker.touch()
    for path in (
        MARKET,
        PLUGIN / "plugin.json",
        PLUGIN / "assets/mark.svg",
        PLUGIN / "server.py",
        PLUGIN / "skills/live-status/SKILL.md",
        PLUGIN / "skills/live-status/agents/openai.yaml",
    ):
        (target / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, target / path)
    mcp = PLUGIN / "mcp.json"
    config = json.loads((ROOT / mcp).read_text(encoding="utf-8"))
    server = config["mcpServers"]["holostark"]
    # Portable manifests accept a bare executable name. Windows may have only
    # the Python launcher on PATH, with python3 pointing to the Store stub.
    if sys.platform == "win32":
        if shutil.which("py"):
            server["command"] = "py"
            server["args"].insert(0, "-3")
        else:
            server["command"] = "python"
    server["args"][-1] = str(port)
    (target / mcp).write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8097)
    parser.add_argument("--output", type=Path, default=DEFAULT)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Expected a console port between 1 and 65535")
    try:
        target = prepare(args.output, args.port)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(target)


if __name__ == "__main__":
    main()
