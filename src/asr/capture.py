"""Browser and Windows WASAPI packet capture for the microphone worker."""
import asyncio
from contextlib import asynccontextmanager, suppress
import json
from pathlib import Path
import shutil
import subprocess

from fastapi import WebSocketDisconnect

ROOT = Path(__file__).resolve().parents[2]


def windows_command():
    helper = ROOT / "scripts/voice_windows_capture.py"
    if not helper.is_file() or not shutil.which("py.exe") or not shutil.which("wslpath"):
        return None
    winpath = subprocess.check_output(["wslpath", "-w", str(helper)], text=True).strip()
    return ["py.exe", "-3", "-I", "-B", "-u", winpath]


def endpoints(command):
    if command:
        try:
            return json.loads(subprocess.check_output([*command, "--list"], timeout=8,
                                                      stderr=subprocess.DEVNULL))
        except (OSError, ValueError, subprocess.SubprocessError):
            return None


@asynccontextmanager
async def capture(command):
    proc = await asyncio.create_subprocess_exec(*command, stdin=-1, stdout=-1, stderr=-1)
    try:
        yield proc.stdout
    finally:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.communicate(), timeout=3)
        except (TimeoutError, BrokenPipeError, ConnectionResetError):
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()


async def packets(receive, command):
    """Stop the Windows helper on disconnect even when the device goes silent."""
    if not command:
        while True:
            msg = await receive()
            if msg["type"] == "websocket.disconnect":
                raise WebSocketDisconnect()
            if msg.get("text") == "stop":
                return
            data = msg.get("bytes")
            if not data or len(data) % 2 or len(data) > 16000:
                raise ValueError("Неверный формат микрофона.")
            yield data
    else:
        async with capture(command) as stream:
            stop = asyncio.create_task(receive())
            read = None
            try:
                while True:
                    read = asyncio.create_task(stream.readexactly(1280 * 4))
                    complete, _ = await asyncio.wait([read, stop], timeout=7,
                                                     return_when=asyncio.FIRST_COMPLETED)
                    if stop in complete:
                        return
                    if read not in complete:
                        raise ValueError("Нет сигнала Windows. Попробуйте микрофон браузера.")
                    yield read.result()
            except asyncio.IncompleteReadError:
                raise ValueError("Микрофон Windows недоступен. Проверьте доступ или выберите браузер.")
            finally:
                for task in (stop, read):
                    if task:
                        task.cancel()
                await asyncio.gather(*(t for t in (stop, read) if t), return_exceptions=True)
