"""Browser and Windows WASAPI packet capture for the microphone worker."""
import asyncio
from contextlib import aclosing, asynccontextmanager, suppress
import json
import subprocess

from fastapi import WebSocketDisconnect

from src.holostark.launcher.capture import speex_library, windows_command as windows_command


def endpoints(command):
    if command and speex_library().is_file():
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


async def profile_packets(receive, command, engine, stopped):
    """Keep reading stop/disconnect while a profile check waits for a service."""
    frames = asyncio.Queue(maxsize=18)

    async def read():
        try:
            async with aclosing(packets(receive, command)) as source:
                async for block in source:
                    if not getattr(engine, "processing", False):
                        if frames.full():
                            raise ValueError("Микрофон перегружен. Повторите запись.")
                        frames.put_nowait(block)
        finally:
            stopped.set()
            while not frames.empty():
                frames.get_nowait()
            frames.put_nowait(None)

    producer = asyncio.create_task(read())
    try:
        while (block := await frames.get()) is not None:
            yield block
        await producer
    finally:
        stopped.set()
        producer.cancel()
        await asyncio.gather(producer, return_exceptions=True)
