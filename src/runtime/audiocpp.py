"""Manage a loopback audio.cpp server for streaming synthesis."""
from http.client import HTTPConnection
import json
from pathlib import Path
import signal
import socket
import subprocess
import sys
from tempfile import NamedTemporaryFile
from threading import Thread
import time

from .mask import IRuntime

HOST = "127.0.0.1"


def _relay_cuda_logs(stderr):
    """Keep native diagnostics while suppressing per-token GGML graph messages."""
    with stderr:
        for line in stderr:
            if line.startswith(b"CUDA Graph id ") and line.rstrip().endswith(b" reused"):
                continue
            if not line.startswith(b"ggml_backend_cuda_graph_compute: CUDA graph warmup complete"):
                sys.stderr.write(line.decode("utf-8", errors="replace"))


class AudioCppRuntime(IRuntime):
    def __init__(self, executable: Path, directory: Path, config: dict):
        self.executable = executable
        self.directory = directory
        self.config = config
        self.port = config["port"]
        self.process: subprocess.Popen | None = None
        self._config_path: Path | None = None

    def _check_health(self):
        client = HTTPConnection(HOST, self.port, timeout=2)
        try:
            client.request("GET", "/health")
            response = client.getresponse()
            if response.status != 200:
                raise RuntimeError(f"audio.cpp health check returned HTTP {response.status}")
        finally:
            client.close()

    def start(self):
        if self.process is not None:
            if self.process.poll() is None:
                return
            self.close()
        if not self.executable.is_file():
            raise FileNotFoundError("Run holostark setup tts to build audio.cpp")
        for model in self.config["models"]:
            if not Path(model["path"]).is_file():
                raise FileNotFoundError(f"Missing model {model['path']}")
        with socket.socket() as check:
            check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            check.bind((HOST, self.port))
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            # Configuration contains private reference transcripts. Do not retain it.
            with NamedTemporaryFile("w", dir=self.directory, suffix=".json", delete=False,
                                    prefix="audio.cpp-", encoding="utf-8") as file:
                self._config_path = Path(file.name)
                json.dump(self.config, file, ensure_ascii=False)
            self.process = subprocess.Popen(
                [str(self.executable), "--config", str(self._config_path), "--no-ui"], cwd=self.directory,
                stderr=subprocess.PIPE if self.config["backend"] == "cuda" else None)
            if self.process.stderr is not None:
                Thread(target=_relay_cuda_logs, args=(self.process.stderr,), daemon=True).start()
            deadline = time.monotonic() + 120
            while self.process.poll() is None:
                if time.monotonic() >= deadline:
                    raise TimeoutError("audio.cpp startup timed out")
                try:
                    self._check_health()
                    return
                except OSError:
                    time.sleep(0.25)
            raise RuntimeError(f"audio.cpp exited with code {self.process.returncode}")
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
            self.process = None
        if self._config_path is not None:
            self._config_path.unlink(missing_ok=True)
            self._config_path = None

    def serve(self):
        """Keep a standalone server in the foreground, including under systemd."""
        def stop(signum, frame):
            raise KeyboardInterrupt

        previous = signal.signal(signal.SIGTERM, stop)
        try:
            self.start()
            code = self.process.wait()
            if code:
                raise RuntimeError(f"audio.cpp exited with code {code}")
        except KeyboardInterrupt:
            pass
        finally:
            signal.signal(signal.SIGTERM, previous)
            self.close()
