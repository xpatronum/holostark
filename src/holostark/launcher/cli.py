"""One entry point for the console, native runtimes and optional services."""
import argparse
from importlib.util import find_spec
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from . import capture, models, native, services
from ..config import MicrophoneSettings, default_config, load_config
from .platform import Host, PROJECT, ROOT, detect_host


# Import probes only. Package names, versions and platform markers live in pyproject.toml.
FEATURES = {
    "tts": ("huggingface_hub",),
    "lab": ("soundfile", "huggingface_hub"),
    "wake": ("pymicro_features", "ai_edge_litert"),
    "mic": ("torch", "torchaudio", "onnxruntime"),
    "capture": ("pyaudiowpatch", "soxr"),
    "evaluation": ("faster_whisper", "scipy"),
}
BACKENDS = ("cpu", "cuda", "metal")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="holostark", description="HoloStark voice assistant")
    actions = parser.add_subparsers(dest="action")
    doctor = actions.add_parser("doctor", help="inspect the host without installing or starting anything")
    doctor.add_argument("--json", action="store_true")
    setup = actions.add_parser("setup", help="prepare one or more optional features")
    setup.add_argument("features", nargs="+", choices=("voice", *FEATURES),
                       help="voice selects lab, mic and Windows capture when available")
    setup.add_argument("--config", type=Path, help="console YAML settings for mic or voice")
    setup.add_argument("--wake-model", metavar="SOURCE",
                       help="install Jarvis v2 (CC BY-NC-SA 4.0) with mic or voice from a file or hf://owner/repo")
    setup.add_argument("--no-download", action="store_true", help="skip model weights, still install packages and build")
    setup.add_argument("--dry-run", action="store_true", help="show the plan without changing the environment")
    run = actions.add_parser("run", help="start a local server (default: console)")
    run.add_argument("target", nargs="?", choices=("console", "lab", "tts"), default="console")
    display = run.add_mutually_exclusive_group()
    display.add_argument("--board", action="store_true", help="show the built-in screen on opening the console")
    display.add_argument("--no-board", action="store_true", help="disable the built-in screen")
    run.add_argument("--no-mic", action="store_true", help="disable microphone models in the console")
    run.add_argument("--config", type=Path, help="console YAML settings (overrides HOLOSTARK_CONFIG)")
    run.add_argument("--port", type=int)
    for command in (setup, run):
        command.add_argument("--backend", choices=BACKENDS, help="override the backend for Drama 3")
    service = actions.add_parser("service", help="install systemd user services without enabling them")
    service.add_argument("names", nargs="+", choices=services.TEMPLATES)
    return parser


def _backend(host: Host, override: str | None = None, *, runtime: bool = False) -> str:
    name = override or os.getenv("DRAMA3_BACKEND")
    if not name and runtime:
        name = native.built_backend(host.system)
    name = name or host.backend
    if name not in BACKENDS:
        raise ValueError("DRAMA3_BACKEND must be cpu, metal or cuda")
    if name == "metal" and host.system != "macos":
        raise ValueError("Metal requires macOS. Select cpu or cuda on this host.")
    return name


def _missing(feature: str, host: Host) -> list[str]:
    if feature == "capture" and host.system == "wsl":
        return []  # The Windows interpreter has its own inventory.
    return [name for name in FEATURES[feature] if find_spec(name) is None]


def _require(features: list[str], host: Host) -> None:
    missing = [name for feature in features for name in _missing(feature, host)]
    if missing:
        extras = ",".join(features)
        raise RuntimeError(f"Missing {', '.join(missing)}. Run 'uv run holostark setup {' '.join(features)}' "
                           f"from the checkout or install '.[{extras}]' in this Python environment.")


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
    profile = native.LocalDrama3.load(ROOT)
    data = {
        "platform": host.system,
        "architecture": host.machine,
        "python": sys.executable,
        "workspace": str(ROOT),
        "backend": _backend(host, runtime=True),
        "build_backend": _backend(host),
        "cuda_toolkit": str(host.cuda_root) if host.cuda_root else None,
        "systemd": host.systemd,
        "codex": shutil.which(os.getenv("HOLOSTARK_CODEX_BIN") or "codex"),
        "cmake": shutil.which("cmake"),
        "git": shutil.which("git"),
        "lab_server": Path(os.getenv("AUDIOCPP_SERVER", native.lab_server(host.system))).is_file(),
        "lab_weights": profile.weights(ROOT).is_file(),
        "local_speech": profile.autostart and not os.getenv("HOLOSTARK_DRAMA3_BASE_URL"),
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
                print(f"setup {feature:10} missing {', '.join(missing)}")


def _cuda_paths(host: Host) -> None:
    if host.cuda_root:
        os.environ["PATH"] = os.pathsep.join([str(host.cuda_root / "bin"), os.environ.get("PATH", "")])
    if host.system in {"linux", "wsl"}:
        dirs = [host.cuda_root / "lib64"] if host.cuda_root else []
        if host.system == "wsl":
            dirs.append(Path("/usr/lib/wsl/lib"))
        paths = [str(d) for d in dirs if d.is_dir()]
        if current := os.getenv("LD_LIBRARY_PATH"):
            paths.append(current)
        if paths:
            os.environ["LD_LIBRARY_PATH"] = os.pathsep.join(paths)


def _features(requested: list[str], host: Host) -> list[str]:
    """Expand the portable voice preset before checking prerequisites or syncing extras."""
    if "voice" not in requested:
        return list(dict.fromkeys(requested))
    selected = ["lab", "mic"]
    if host.system == "windows" or (host.system == "wsl" and capture.windows_command()):
        selected.append("capture")
    selected.extend(name for name in requested if name != "voice")
    return list(dict.fromkeys(selected))


class MicrophoneSetup:
    """Prepare a console microphone without selecting Voice Lab or starting a server."""

    def __init__(self, settings: MicrophoneSettings, *, source: str | None = None, download: bool = True):
        self.micro = settings.micro_wake_word
        self.download = download
        self.source = source or (settings.wake_word.source if settings.wake_word else None)
        if not download and self.source and self.source.startswith("hf://"):
            self.source = None

    def ensure(self, host: Host) -> None:
        build = not native.mic_ready(host.system, wake=bool(self.source))
        if build:
            for tool in (["cmake"] if os.getenv("AUDIOCPP_SRC") else ["cmake", "git"]):
                if not shutil.which(tool):
                    raise RuntimeError(f"Install {tool} to build microphone support or run with --no-mic.")
        extras = ["mic", "wake"] if self.micro else ["mic"]
        if any(_missing(name, host) for name in extras):
            print("Installing microphone dependencies", flush=True)
            _sync(extras, host)
        if build:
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
        raise ValueError("--config only applies to mic or voice setup")
    if args.wake_model is not None:
        if "mic" not in features or not args.wake_model:
            raise ValueError("--wake-model requires mic or voice and a model source")
        if args.no_download and args.wake_model.startswith("hf://"):
            raise ValueError("--no-download requires a local file for --wake-model")
    speech = "lab" in features or "tts" in features
    if args.backend and not speech:
        raise ValueError("--backend only applies to lab or tts")
    backend = _backend(host, args.backend) if speech else None
    if "capture" in features and host.system not in {"windows", "wsl"}:
        raise ValueError("WASAPI requires Windows or WSL. Use 'holostark setup mic' and browser input here.")
    if "capture" in features and host.system == "wsl" and not capture.windows_command():
        raise ValueError("WSL capture needs py.exe, wslpath and Windows interop. Use browser input instead.")
    mic = None
    if "mic" in features:
        mic = MicrophoneSetup(load_config(args.config).microphone, source=args.wake_model,
                              download=not args.no_download)
        if mic.micro and "wake" not in features:
            features.append("wake")
    print(f"{host.system} / {host.machine} | {ROOT}", flush=True)
    for feature in features:
        print(f"setup {feature}" + (f" ({backend})" if feature in {"lab", "tts"} else ""), flush=True)
    if mic and mic.source:
        print("Jarvis v2 wake word (CC BY-NC-SA 4.0, noncommercial)", flush=True)
    if not args.no_download:
        if backend:
            print("Drama 3 weights: 22.9 GiB", flush=True)
        if "mic" in features:
            print("Microphone weights: GigaAM, WeSpeaker, Silero VAD", flush=True)
        if "evaluation" in features:
            print("Evaluation weights: Whisper large-v3", flush=True)
    if args.dry_run:
        return
    if backend == "cuda":
        _cuda_paths(host)
        if not shutil.which("nvcc"):
            raise RuntimeError("CUDA build needs nvcc. Set CUDA_HOME or use --backend cpu.")
    tools = []
    if backend or "mic" in features:
        tools.append("cmake")
        if backend or not os.getenv("AUDIOCPP_SRC"):
            tools.append("git")
    for tool in tools:
        if not shutil.which(tool):
            raise RuntimeError(f"Install {tool} and make it available on PATH.")
    extras = [f for f in features if f != "tts" or not args.no_download]
    if extras:
        _sync(extras, host)
    if speech:
        native.setup_lab(backend, download=not args.no_download)
    for feature in features:
        if feature == "mic":
            native.setup_mic()
            mic.install_weights()
        elif feature == "capture":
            capture.setup_capture()
        elif feature == "evaluation" and not args.no_download:
            models.whisper_weights()


def _run(args, host: Host) -> None:
    target = args.target
    if (args.board or args.no_board) and target != "console":
        raise ValueError("--board and --no-board only apply to the console")
    if args.no_mic and target != "console":
        raise ValueError("--no-mic only applies to the console")
    if args.config is not None and target != "console":
        raise ValueError("--config only applies to the console")
    if args.backend and target not in ("lab", "tts"):
        raise ValueError("--backend only applies to lab or tts")
    if args.port is not None and not 1 <= args.port <= 65535:
        raise ValueError("Port must be between 1 and 65535")
    if target == "console" and not args.no_mic:
        mic = load_config(args.config).microphone
        if mic.active and mic.auto_setup:
            MicrophoneSetup(mic).ensure(host)
    python = sys.executable
    if target in ("lab", "tts"):
        if target == "lab":
            _require(["lab"], host)
        os.environ["DRAMA3_BACKEND"] = _backend(host, args.backend, runtime=True)
        if os.environ["DRAMA3_BACKEND"] == "cuda":
            _cuda_paths(host)
        os.environ.setdefault("OMP_NUM_THREADS", "8")
        if target == "tts":
            from src.tts.presets import serve
            if args.port is not None:
                os.environ["DRAMA3_NATIVE_PORT"] = str(args.port)
            return serve()
        app = "src.tts.drama3:app"
        port = args.port or os.getenv("DRAMA3_PORT", "8095")
        flags = []
    else:
        local = default_config(ROOT)
        if config := args.config or os.getenv("HOLOSTARK_CONFIG") or (local if local.is_file() else None):
            # Resolve against the caller's directory before switching to HOLOSTARK_HOME.
            os.environ["HOLOSTARK_CONFIG"] = str(Path(config).expanduser().resolve(strict=True))
        if args.board or args.no_board:
            os.environ["HOLOSTARK_DISPLAY"] = "board" if args.board else "off"
        if args.no_mic:
            os.environ["HOLOSTARK_MIC"] = "off"
        # A managed audio.cpp child needs the CUDA visibility of its parent.
        # Microphone providers explicitly select their CPU backend.
        if not native.LocalDrama3.load(ROOT).autostart or os.getenv("HOLOSTARK_DRAMA3_BASE_URL"):
            os.environ["CUDA_VISIBLE_DEVICES"] = ""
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
    args = parser.parse_args((argv if argv is not None else sys.argv[1:]) or ["run"])
    host = detect_host()
    try:
        if args.action == "doctor":
            _doctor(host, args.json)
        elif args.action == "setup":
            _setup(args, host)
        elif args.action == "service":
            if not host.systemd:
                raise RuntimeError("User services require Linux with systemd. Use 'holostark run' on this host.")
            _require([name for name in args.names if name != "tts"], host)
            ROOT.mkdir(parents=True, exist_ok=True)
            services.install_services(args.names)
        else:
            os.umask(0o077)
            _run(args, host)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"holostark: {exc}\n")
    return 0
