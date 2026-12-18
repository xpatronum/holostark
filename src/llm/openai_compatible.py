"""One Chat Completions adapter for hosted and local OpenAI-compatible servers."""
from collections.abc import AsyncIterator
import json

import httpx

from src.holostark.errors import ProviderError
from .mask import ILLMProvider
from .sse import VisibleText, post_sse


class OpenAICompatibleProvider(ILLMProvider):
    RESERVED = frozenset({
        "model", "messages", "stream", "tools", "tool_choice", "functions", "function_call",
        "max_tokens", "max_completion_tokens", "n",
    })

    def __init__(self, *, base_url: str, model: str, api_key: str | None = None,
                 max_tokens: int = 1024, extra_body: dict | None = None,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model = model
        self.api_key = api_key
        self.max_tokens = max_tokens
        self.extra_body = dict(extra_body or {})
        if self.RESERVED.intersection(self.extra_body):
            raise ValueError("extra_body cannot override protocol fields or enable tools")
        self.transport = transport

    async def stream(self, messages: list[dict[str, str]]) -> AsyncIterator[str]:
        body = dict(self.extra_body, model=self.model, messages=messages,
                    max_tokens=self.max_tokens, stream=True)
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        visible = VisibleText()
        emitted = False
        async with post_sse(self.url, headers, body, self.transport) as events:
            async for event, raw in events:
                if event == "error":
                    raise ProviderError("Chat completion failed.")
                if event != "message":
                    continue
                if raw.strip() == "[DONE]":
                    if tail := visible.finish():
                        emitted = True
                        yield tail
                    if not emitted:
                        raise ProviderError("Model returned no visible answer.")
                    return
                item = json.loads(raw)
                if not isinstance(item, dict) or item.get("error"):
                    raise ValueError
                choices = item["choices"]
                if not isinstance(choices, list):
                    raise ValueError
                for choice in choices:
                    if not isinstance(choice, dict):
                        raise ValueError
                    if choice.get("index", 0) != 0:
                        continue
                    if choice.get("finish_reason") in {"tool_calls", "function_call", "content_filter", "length"}:
                        raise ProviderError("Chat completion ended without a final answer.")
                    delta = choice.get("delta", {})
                    if not isinstance(delta, dict):
                        raise ValueError
                    if (delta.get("role", "assistant") != "assistant"
                            or delta.get("tool_calls") or delta.get("function_call")):
                        continue
                    content = delta.get("content")
                    if content is not None and (text := visible.feed(content)):
                        emitted = True
                        yield text
        raise ProviderError("Chat completion stream ended unexpectedly.")
