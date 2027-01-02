"""Start the console or prepare optional microphone input."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from . import capture, models, native
from ..config import MicrophoneSettings, load_config
from ..features import FEATURES, missing as missing_modules
from .platform import Host, PROJECT, ROOT, detect_host


PRESETS = {"stt": ("mic",), "voice": ("mic",), "all": ("mic",)}
EXTRAS = {"mic": "stt"}
SPEECH_HELP = "Configure voice.tts in your console YAML. See docs/speech.md."


def _local_target(name: str) -> str:
    if name in ("tts", "lab", "evaluation"):
        raise argparse.ArgumentTypeError(SPEECH_HELP)
    return name


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="holostark", description="Agent management and optional voice services",
        epilog="Run holostark-agent board to open the dashboard. " + SPEECH_HELP,
    )
    actions = parser.add_subparsers(dest="action")
    doctor = actions.add_parser("doctor", help="inspect the host without installing or starting anything")
    doctor.add_argument("--json", action="store_true")
    transcribe = actions.add_parser("transcribe", help="transcribe a 16-bit PCM WAV file locally")
    transcribe.add_argument("file", type=Path)
    setup = actions.add_parser("setup", help="prepare one or more optional features")
    setup.add_argument("features", nargs="+", type=_local_target, choices=(*PRESETS, *FEATURES),
                       help="stt, voice and all prepare voice input and available microphone capture")
    setup.add_argument("--config", type=Path, help="console YAML settings for voice input")
    setup.add_argument("--wake-model", metavar="SOURCE",
                       help="install Jarvis v2 (CC BY-NC-SA 4.0) for voice input from a file or hf://owner/repo")
    setup.add_argument("--no-download", action="store_true", help="skip model weights, still install packages and build")
    setup.add_argument("--dry-run", action="store_true", help="show the plan without changing the environment")
    run = actions.add_parser("run", help="start the local console")
    run.add_argument("target", nargs="?", type=_local_target, choices=("console",), default="console")
    display = run.add_mutually_exclusive_group()
    display.add_argument("--board", action="store_true", help="show the built-in screen on opening the console")
    display.add_argument("--no-board", action="store_true", help="disable the built-in screen")
    run.add_argument("--agents", metavar="DIR", nargs="?", type=Path, const=Path("agents"),
                     help="enable manual control of trusted Python agents (default directory: ./agents)")
    run.add_argument("--no-mic", action="store_true", help="disable microphone models in the console")
    run.add_argument("--config", type=Path, help="console YAML settings (overrides HOLOSTARK_CONFIG)")
    run.add_argument("--port", type=int)
    return parser


def _missing(feature: str, host: Host) -> list[str]:
    if feature == "capture" and host.system == "wsl":
        return []  # The Windows interpreter has its own inventory.
    return missing_modules(feature)


def _require(features: list[str], host: Host) -> None:
    missing = [name for feature in features for name in _missing(feature, host)]
    if missing:
        extras = {EXTRAS.get(feature, feature) for feature in features}
        if "stt" in extras:
            extras.discard("capture")
        names = ",".join(sorted(extras))
        raise RuntimeError(f"Missing {', '.join(missing)}. Run uv pip install 'holostark[{names}]' "
                           f"or run 'uv run holostark setup {' '.join(features)}' from the checkout.")


def _sync(features: list[str], host: Host) -> None:
    # Let uv handle its own project environment. Never change a system or foreign venv.
    managed = Path(os.getenv("UV_PROJECT_ENVIRONMENT", ".venv"))
    in_project = (PROJECT / managed).resolve() == Path(sys.prefix).resolve()
    if in_project and sys.prefix != sys.base_prefix and (PROJECT / "uv.lock").is_file() and shutil.which("uv"):
        cmd = ["uv", "sync", "--locked", "--inexact"]
        for feature in features:
            cmd.extend(["--extra", feature])
        subprocess.run(cmd, check=True, cwd=PROJECT)
    _require(features, host)


def _doctor(host: Host, as_json: bool) -> None:
    data = {
        "platform": host.system,
        "architecture": host.machine,
        "python": sys.executable,
        "workspace": str(ROOT),
        "codex": shutil.which(os.getenv("HOLOSTARK_CODEX_BIN") or "codex"),
        "cmake": shutil.which("cmake"),
        "git": shutil.which("git"),
        "wake_model": models.JarvisModel().path.is_file(),
        "mic_library": native.mic_library(host.system).is_file(),
        "mic_weights": all((ROOT / ".models" / name).is_file() for name in models.MIC_FILES),
        "capture": "WASAPI + browser" if capture.windows_command() and capture.speex_library().is_file() else "browser",
        "missing_modules": {f: _missing(f, host) for f in FEATURES if f != "capture" or host.system == "windows"},
    }
    if as_json:
        print(json.dumps(data, indent=2))
    else:
        for key, value in data.items():
            if key != "missing_modules":
                print(f"{key:16} {value if value is not None else 'not found'}")
        for feature, missing in data["missing_modules"].items():
            if missing:
                print(f"setup {EXTRAS.get(feature, feature):10} missing {', '.join(missing)}")


def _features(requested: list[str], host: Host) -> list[str]:
    """Keep the Windows helper optional on WSL, which also supports browser input."""
    selected = []
    for name in requested:
        selected.extend(PRESETS.get(name, (name,)))
        if name in PRESETS and (
            host.system == "windows" or (host.system == "wsl" and capture.windows_command())
        ):
            selected.append("capture")
    return list(dict.fromkeys(selected))


class MicrophoneSetup:
    """Prepare the microphone independently of the console process."""

    def __init__(self, settings: MicrophoneSettings, *, source: str | None = None, download: bool = True):
        self.download = download
        self.source = source or (settings.wake_word.source if settings.wake_word else None)
        if not download and self.source and self.source.startswith("hf://"):
            self.source = None

    @staticmethod
    def check_tools() -> None:
        for tool in (["cmake"] if os.getenv("AUDIOCPP_SRC") else ["cmake", "git"]):
            if not shutil.which(tool):
                raise RuntimeError(f"Install {tool} to build microphone support or run with --no-mic.")

    def ensure(self, host: Host) -> None:
        if not native.mic_ready(host.system, wake=bool(self.source)):
            self.check_tools()
            print("Building audio.cpp for the microphone", flush=True)
            native.setup_mic()
        self.install_weights()

    def install_weights(self) -> None:
        if self.download:
            models.mic_weights()
        if self.source:
            model = models.JarvisModel()
            if model.path.is_file():
                model.verified()
            else:
                print("Installing Jarvis v2 (CC BY-NC-SA 4.0, noncommercial)", flush=True)
                model.install(self.source)


def _setup(args, host: Host) -> None:
    features = _features(args.features, host)
    if args.config is not None and "mic" not in features:
        raise ValueError("--config requires voice input setup (stt, mic, voice or all)")
    if args.wake_model is not None:
        if "mic" not in features or not args.wake_model:
            raise ValueError("--wake-model requires voice input setup and a model source")
        if args.no_download and args.wake_model.startswith("hf://"):
            raise ValueError("--no-download requires a local file for --wake-model")
    if "capture" in features and host.system not in {"windows", "wsl"}:
        raise ValueError("WASAPI requires Windows or WSL. Use 'holostark setup mic' and browser input here.")
    if "capture" in features and host.system == "wsl" and not capture.windows_command():
        raise ValueError("WSL capture needs py.exe, wslpath and Windows interop. Use browser input instead.")
    mic = None
    if "mic" in features:
        mic = MicrophoneSetup(load_config(args.config).microphone, source=args.wake_model,
                              download=not args.no_download)
    print(f"{host.system} / {host.machine} | {ROOT}", flush=True)
    for feature in features:
        print(f"setup {feature}", flush=True)
    if mic and mic.source:
        print("Jarvis v2 wake word (CC BY-NC-SA 4.0, noncommercial)", flush=True)
    if mic and mic.download:
        print("Microphone weights: GigaAM, WeSpeaker, Silero VAD", flush=True)
    if args.dry_run:
        return
    if mic:
        mic.check_tools()
    _sync(features, host)
    for feature in features:
        if feature == "mic":
            native.setup_mic()
            mic.install_weights()
        elif feature == "capture":
            capture.setup_capture()


def _run(args, host: Host) -> None:
    if args.agents is not None:
        if args.no_board:
            raise ValueError("--agents requires the built-in console screen")
        # Validate permissions before any model setup or working-directory change.
        config = load_config(args.config).with_agents(args.agents)
        os.environ["HOLOSTARK_CONSOLE_AGENTS"] = config.board.agent_directory
    else:
        os.environ.pop("HOLOSTARK_CONSOLE_AGENTS", None)
    if args.port is not None and not 1 <= args.port <= 65535:
        raise ValueError("Port must be between 1 and 65535")
    if not args.no_mic:
        mic = load_config(args.config).microphone
        if mic.active and mic.auto_setup and not _missing("mic", host):
            MicrophoneSetup(mic).ensure(host)
    python = sys.executable
    local = ROOT / "configs" / "console.local.yaml"
    if config := args.config or os.getenv("HOLOSTARK_CONFIG") or (local if local.is_file() else None):
        # Resolve against the caller's directory before switching to HOLOSTARK_HOME.
        os.environ["HOLOSTARK_CONFIG"] = str(Path(config).expanduser().resolve(strict=True))
    if args.board or args.no_board:
        os.environ["HOLOSTARK_DISPLAY"] = "board" if args.board else "off"
    if args.no_mic:
        os.environ["HOLOSTARK_MIC"] = "off"
    os.environ.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="2", MKL_NUM_THREADS="2")
    os.environ["PATH"] = os.pathsep.join([str(Path.home() / ".local/bin"), os.environ.get("PATH", "")])
    app = "src.holostark.app:app"
    port = args.port or os.getenv("LIVE_VOICE_PORT", "8097")
    os.environ["LIVE_VOICE_PORT"] = str(port)
    flags = ["--no-proxy-headers", "--ws", "auto", "--ws-max-size", "16384", "--ws-max-queue", "18"]
    cmd = [python, "-B", "-m", "uvicorn", app, "--host", "127.0.0.1", "--port", str(port),
           "--workers", "1", "--no-access-log", *flags]
    os.environ["HOLOSTARK_HOME"] = str(ROOT)
    ROOT.mkdir(parents=True, exist_ok=True)
    os.chdir(ROOT)
    if host.system == "windows":
        raise SystemExit(subprocess.call(cmd))
    os.execv(python, cmd)


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    argv = (argv if argv is not None else sys.argv[1:]) or ["run"]
    if argv[:2] == ["service", "lab"]:
        parser.error(SPEECH_HELP)
    args = parser.parse_args(argv)
    host = detect_host()
    try:
        if args.action == "doctor":
            _doctor(host, args.json)
        elif args.action == "transcribe":
            _require(["mic"], host)
            from src.asr.transcribe import transcribe

            print(transcribe(args.file))
        elif args.action == "setup":
            _setup(args, host)
        else:
            os.umask(0o077)
            _run(args, host)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"holostark: {exc}\n")
    return 0
