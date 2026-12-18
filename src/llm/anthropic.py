"""Anthropic Messages streaming adapter."""
from collections.abc import AsyncIterator
import json

import httpx

from src.holostark.errors import ProviderError
from .mask import ILLMProvider
from .sse import VisibleText, post_sse


class AnthropicProvider(ILLMProvider):
    def __init__(self, *, base_url: str, model: str, api_key: str | None = None,
                 max_tokens: int = 1024, transport: httpx.AsyncBaseTransport | None = None):
        self.url = base_url.rstrip("/") + "/messages"
        self.model = model
        self.api_key = api_key
        self.max_tokens = max_tokens
        self.transport = transport

    async def stream(self, messages: list[dict[str, str]]) -> AsyncIterator[str]:
        body = dict(model=self.model, max_tokens=self.max_tokens, stream=True,
                    messages=[m for m in messages if m["role"] != "system"])
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        if system:
            body["system"] = system
        headers = {"anthropic-version": "2023-06-01"}
        if self.api_key:
            headers["x-api-key"] = self.api_key
        visible = VisibleText()
        emitted = False
        async with post_sse(self.url, headers, body, self.transport) as events:
            async for event, raw in events:
                item = json.loads(raw)
                if not isinstance(item, dict) or item.get("error") or event == "error":
                    raise ProviderError("Anthropic request failed.")
                kind = item["type"]
                if event not in ("message", kind) or kind == "error":
                    raise ValueError
                if kind == "message_stop":
                    if tail := visible.finish():
                        emitted = True
                        yield tail
                    if not emitted:
                        raise ProviderError("Model returned no visible answer.")
                    return
                if kind == "message_delta":
                    reason = item["delta"]["stop_reason"]
                    if reason in {"tool_use", "pause_turn", "max_tokens", "model_context_window_exceeded"}:
                        raise ProviderError("Anthropic stopped before completing the answer.")
                    continue
                if kind == "content_block_start":
                    block, expected = item["content_block"], "text"
                elif kind == "content_block_delta":
                    block, expected = item["delta"], "text_delta"
                else:
                    continue
                if block["type"] == expected and (text := visible.feed(block["text"])):
                    emitted = True
                    yield text
        raise ProviderError("Anthropic stream ended unexpectedly.")
