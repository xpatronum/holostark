"""Run just the workspace API on a per-user Unix socket."""

import os
import socket
import stat
from pathlib import Path

import uvicorn

from src.holostark.hub.api.serve import app


def run():
    if os.name != "posix":
        raise SystemExit("Use Linux, macOS or WSL for the workspace Unix socket.")
    path = Path(os.getenv("HOLOSTARK_SOCKET", str(Path.home() / ".local/share/holostark/board/api.sock")))
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = path.parent.stat()
    if directory.st_uid != os.getuid() or directory.st_mode & 0o077:
        raise PermissionError("Use a private socket directory")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        if path.is_socket():
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as check:
                try:
                    check.connect(str(path))
                except ConnectionRefusedError:
                    path.unlink()
                else:
                    raise RuntimeError("Workspace already running")
        listener.bind(str(path))
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        listener.listen()
        try:
            server = uvicorn.Server(
                uvicorn.Config(
                    app, access_log=False, proxy_headers=False, ws="none", timeout_graceful_shutdown=5
                )
            )
            server.run(sockets=[listener])
        finally:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    run()
