"""Codex CLI app-server over private stdio. One ephemeral thread per voice turn."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress
import json
import os
import signal
import tempfile

from src.holostark.errors import ProviderError
from .mask import AgentEvent, AgentRequest, ApprovalRequired, IAgentHarness, TextDelta, TurnCompleted


_DISABLED = (
    "shell_tool", "unified_exec", "plugins", "apps", "hooks", "multi_agent",
    "multi_agent_v2", "image_generation", "view_image", "browser_use", "memories", "goals",
)
_FAILURE = "Codex CLI не ответил. Проверьте вход через codex login и доступность модели."


class _ApprovalRequested(Exception):
    """Unwind stdio and reap the child before reporting an approval event."""


class _Rpc:
    def __init__(self, process, timeout):
        self.process = process
        self.deadline = asyncio.get_running_loop().time() + timeout

    async def send(self, method, **fields):
        line = json.dumps({"method": method, **fields}, ensure_ascii=False)
        self.process.stdin.write(line.encode() + b"\n")
        async with asyncio.timeout_at(self.deadline):
            await self.process.stdin.drain()

    async def receive(self):
        async with asyncio.timeout_at(self.deadline):
            raw = await self.process.stdout.readline()
        if not raw:
            raise ProviderError(_FAILURE)
        event = json.loads(raw)
        if "id" in event and "method" in event:
            # Never grant an approval, answer a tool or supply credentials over RPC.
            if str(event["method"]).endswith("/requestApproval"):
                raise _ApprovalRequested
            raise ProviderError("Codex запросил действие. В голосовом режиме доступны только ответы.")
        if "error" in event:
            raise ProviderError(_FAILURE)
        return event

    async def request(self, number, method, **params):
        await self.send(method, id=number, params=params)
        while True:
            event = await self.receive()
            if event.get("id") == number:
                return event["result"]

    async def start(self, cwd, messages, model, effort):
        await self.request(1, "initialize", clientInfo={"name": "holostark", "version": "1.0"})
        await self.send("initialized")
        # A TOML override of mcp_servers={} merges with, rather than clears, user config.
        config = (await self.request(2, "config/read", cwd=cwd))["config"]
        servers = {name: {"enabled": False} for name in config.get("mcp_servers", {})}
        instructions = [m["content"] for m in messages if m["role"] == "system"]
        instructions.append(
            "Ты голосовой собеседник. Ввод содержит историю диалога в JSON. "
            "Ответь вслух на последнюю реплику пользователя. Не вызывай инструменты, "
            "не читай файлы и не выполняй команды. Не утверждай, что совершил действие."
        )
        result = await self.request(
            3, "thread/start", cwd=cwd, sandbox="read-only", approvalPolicy="never",
            ephemeral=True, model=model, developerInstructions="\n".join(instructions),
            config={"mcp_servers": servers, "web_search": "disabled"},
        )
        if (result["sandbox"]["type"] != "readOnly" or result["sandbox"].get("networkAccess")
                or result["approvalPolicy"] != "never"):
            raise ProviderError("CLI не применил ограничения голосового режима.")
        thread = result["thread"]["id"]
        history = [m for m in messages if m["role"] in ("user", "assistant")]
        await self.send("turn/start", id=4, params={
            "threadId": thread, "effort": effort,
            "input": [{"type": "text", "text": json.dumps(history, ensure_ascii=False)}],
        })
        return thread

    async def answer(self, thread):
        spoken = set()
        allowed = set()
        while True:
            event = await self.receive()
            method, params = event.get("method"), event.get("params", {})
            if params.get("threadId") != thread:
                continue
            if method == "turn/completed":
                if params["turn"]["status"] != "completed" or not spoken:
                    raise ProviderError(_FAILURE)
                return
            if method in ("item/started", "item/completed"):
                item = params["item"]
                if item["type"] != "agentMessage" or item.get("phase") == "commentary":
                    continue
                key = item["id"]
                if method == "item/started":
                    allowed.add(key)
                elif key not in spoken and item.get("text"):
                    spoken.add(key)
                    yield item["text"]
            elif method == "item/agentMessage/delta" and params["itemId"] in allowed:
                if params["delta"]:
                    spoken.add(params["itemId"])
                    yield params["delta"]


async def _close(process):
    process.stdin.close()
    if process.returncode is None:
        with suppress(ProcessLookupError):
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGTERM)
            else:
                process.terminate()
    try:
        # Drain stdout too, in case the transport has paused due to backpressure.
        await asyncio.wait_for(process.communicate(), timeout=1)
    except TimeoutError:
        with suppress(ProcessLookupError):
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        await process.communicate()


class CodexHarness(IAgentHarness):
    """Reuse the local CLI login. No text is passed as a command argument."""

    def __init__(self, *, model: str | None = None, effort: str | None = None, timeout: float = 90):
        self.binary = os.getenv("HOLOSTARK_CODEX_BIN") or "codex"
        self.model = model or os.getenv("HOLOSTARK_CODEX_MODEL") or None
        self.effort = effort or os.getenv("HOLOSTARK_CODEX_EFFORT") or "low"
        self.timeout = timeout

    async def stream(self, request: AgentRequest) -> AsyncIterator[AgentEvent]:
        flags = [arg for feature in _DISABLED for arg in ("--disable", feature)]
        try:
            with tempfile.TemporaryDirectory(prefix="holostark-") as cwd:
                process = await asyncio.create_subprocess_exec(
                    self.binary, "app-server", "--listen", "stdio://", *flags,
                    "-c", 'web_search="disabled"', cwd=cwd, start_new_session=os.name == "posix",
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL, limit=4 * 1024 * 1024,
                )
                try:
                    rpc = _Rpc(process, self.timeout)
                    thread = await rpc.start(cwd, request.messages, self.model, self.effort)
                    async for delta in rpc.answer(thread):
                        yield TextDelta(delta)
                finally:
                    await _close(process)
            yield TurnCompleted()
        except _ApprovalRequested:
            yield ApprovalRequired()
            raise ProviderError("Codex запросил разрешение. Подтверждение не отправлено.") from None
        except FileNotFoundError:
            raise ProviderError("Не найден Codex CLI. Проверьте PATH или HOLOSTARK_CODEX_BIN.") from None
        except TimeoutError:
            raise ProviderError("Время ожидания Codex CLI истекло.") from None
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise ProviderError(_FAILURE) from None
