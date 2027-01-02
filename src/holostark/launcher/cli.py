"""Start the local console or use a configured transcription provider."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from . import capture
from ..config import load_config
from ..features import FEATURES, missing
from .platform import Host, ROOT, detect_host


SPEECH_HELP = "Configure voice.tts in your console YAML. See docs/speech.md."
INPUT_HELP = "Install 'holostark[stt]' and configure voice.stt in your console YAML. See docs/live-voice.md."


def _target(name: str) -> str:
    if name in ("tts", "lab", "evaluation"):
        raise argparse.ArgumentTypeError(SPEECH_HELP)
    if name in ("stt", "mic", "voice", "all"):
        raise argparse.ArgumentTypeError(INPUT_HELP)
    return name


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="holostark", description="Agent management and optional voice services",
        epilog="Run holostark agent board to open the dashboard. " + INPUT_HELP + " " + SPEECH_HELP,
    )
    actions = parser.add_subparsers(dest="action")
    actions.add_parser("agent", help="manage local agents, messages and tasks")
    actions.add_parser("workspace", help="serve the shared workspace on a private Unix socket")
    from ..agents.cli import serve_command

    serve_command(actions, "serve-agent")
    doctor = actions.add_parser("doctor", help="inspect the host without installing or starting anything")
    doctor.add_argument("--json", action="store_true")
    transcribe = actions.add_parser("transcribe", help="send a 16-bit PCM WAV file to the selected recognizer")
    transcribe.add_argument("file", type=Path)
    transcribe.add_argument("--asr", metavar="ID", help="select an ASR provider registered by the server")
    setup = actions.add_parser("setup", help="prepare optional Windows audio capture")
    setup.add_argument("target", type=_target, choices=("capture",))
    setup.add_argument("--dry-run", action="store_true", help="show the plan without changing the environment")
    run = actions.add_parser("run", help="start the local console")
    run.add_argument("target", nargs="?", type=_target, choices=("console",), default="console")
    display = run.add_mutually_exclusive_group()
    display.add_argument("--board", action="store_true", help="show the built-in screen on opening the console")
    display.add_argument("--no-board", action="store_true", help="disable the built-in screen")
    run.add_argument("--agents", metavar="DIR", nargs="?", type=Path, const=Path("agents"),
                     help="enable manual control of trusted Python agents (default directory: ./agents)")
    run.add_argument("--no-mic", action="store_true", help="disable microphone input in the console")
    run.add_argument("--port", type=int)
    for command in (transcribe, run):
        command.add_argument("--config", type=Path, help="console YAML settings (overrides HOLOSTARK_CONFIG)")
    return parser


def _require(feature: str, extra: str) -> None:
    if modules := missing(feature):
        raise RuntimeError(f"Missing {', '.join(modules)}. Run uv pip install 'holostark[{extra}]'.")


def _doctor(host: Host, as_json: bool) -> None:
    # Inspect the local Python environment without importing plugins or starting Windows helpers.
    wasapi = capture.supported(host.system) and capture.speex_library().is_file()
    data = {
        "platform": host.system,
        "architecture": host.machine,
        "python": sys.executable,
        "workspace": str(ROOT),
        "codex": shutil.which(os.getenv("HOLOSTARK_CODEX_BIN") or "codex"),
        "capture": "WASAPI + browser" if wasapi else "browser",
        "missing_modules": {f: missing(f) for f in FEATURES if f != "capture" or host.system == "windows"},
    }
    if as_json:
        print(json.dumps(data, indent=2))
    else:
        for key, value in data.items():
            if key != "missing_modules":
                print(f"{key:16} {value if value is not None else 'not found'}")
        for feature, modules in data["missing_modules"].items():
            if modules:
                extra = "stt" if feature == "mic" else feature
                print(f"holostark[{extra}] missing {', '.join(modules)}")


def _setup_capture(host: Host, dry_run: bool) -> None:
    if not capture.supported(host.system):
        raise RuntimeError("WASAPI requires Windows or WSL with py.exe and wslpath. Browser input is available.")
    if dry_run:
        print(f"{host.system} / {host.machine} | setup capture")
        return
    if host.system == "windows":
        _require("capture", "capture")
    capture.setup_capture()


def _transcribe(args) -> str:
    _require("mic", "stt")
    from ..asr.transcribe import WaveInputError, transcribe
    from ..registry import build_registry

    config = load_config(args.config)
    try:
        providers = build_registry(config, select_asr=args.asr is None)
        choices = providers.describe().get("asr", {})
    except Exception:
        raise RuntimeError("Failed to load the configured speech providers.") from None
    if not choices:
        raise RuntimeError("No recognizer registered. " + INPUT_HELP)
    if args.asr is not None and args.asr not in choices:
        raise RuntimeError("Unknown --asr ID. Select a registered recognizer.")
    try:
        text = transcribe(args.file, lambda: providers.create("asr", args.asr))
        if not isinstance(text, str):
            raise TypeError("Invalid transcript")
        return text
    except WaveInputError:
        raise
    except Exception:
        # Plugin and remote exceptions may contain credentials or private audio.
        raise RuntimeError("Transcription failed. Check the WAV file and the selected recognizer.") from None


def _run(args, host: Host) -> None:
    if args.port is not None and not 1 <= args.port <= 65535:
        raise ValueError("Port must be between 1 and 65535")
    if args.no_board and args.agents is not None:
        raise ValueError("--agents requires the built-in console screen")
    # Resolve relative paths before switching to HOLOSTARK_HOME.
    local = ROOT / "configs" / "console.local.yaml"
    if source := args.config or os.getenv("HOLOSTARK_CONFIG") or (local if local.is_file() else None):
        os.environ["HOLOSTARK_CONFIG"] = str(Path(source).expanduser().resolve(strict=True))
    if args.no_mic:
        os.environ["HOLOSTARK_MIC"] = "off"
    config = load_config()
    if args.agents is not None:
        config = config.with_agents(args.agents)
        os.environ["HOLOSTARK_CONSOLE_AGENTS"] = config.board.agent_directory
    else:
        os.environ.pop("HOLOSTARK_CONSOLE_AGENTS", None)
    if args.board or args.no_board:
        os.environ["HOLOSTARK_DISPLAY"] = "board" if args.board else "off"
    os.environ["PATH"] = os.pathsep.join([str(Path.home() / ".local/bin"), os.environ.get("PATH", "")])
    port = args.port or os.getenv("LIVE_VOICE_PORT", "8097")
    os.environ["LIVE_VOICE_PORT"] = str(port)
    cmd = [sys.executable, "-B", "-m", "uvicorn", "holostark.app:app", "--host", "127.0.0.1",
           "--port", str(port), "--workers", "1", "--no-access-log", "--no-proxy-headers",
           "--ws", "auto", "--ws-max-size", "16384", "--ws-max-queue", "18"]
    os.environ["HOLOSTARK_HOME"] = str(ROOT)
    ROOT.mkdir(parents=True, exist_ok=True)
    os.chdir(ROOT)
    if host.system == "windows":
        raise SystemExit(subprocess.call(cmd))
    os.execv(sys.executable, cmd)


def main(argv: list[str] | None = None) -> int:
    argv = (argv if argv is not None else sys.argv[1:]) or ["run"]
    if argv[0] == "agent":
        from ..hub.cli import main as agent_main

        return agent_main(argv[1:], prog="holostark agent") or 0
    parser = _parser()
    if argv[:2] == ["service", "lab"]:
        parser.error(SPEECH_HELP)
    args = parser.parse_args(argv)
    if args.action == "serve":
        from ..hub.cli import dispatch

        return dispatch(parser, args)
    try:
        if args.action == "workspace":
            from ..hub.__main__ import run as serve_workspace

            serve_workspace()
            return 0
        host = detect_host()
        if args.action == "doctor":
            _doctor(host, args.json)
        elif args.action == "transcribe":
            print(_transcribe(args))
        elif args.action == "setup":
            _setup_capture(host, args.dry_run)
        else:
            os.umask(0o077)
            _run(args, host)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"holostark: {exc}\n")
    return 0
