"""Bounded server-sent events and filtering shared by streaming model adapters."""
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import re

import httpx

from src.holostark.errors import ProviderError


_MAX_RECORD = 1 << 20


async def iter_sse(response: httpx.Response) -> AsyncIterator[tuple[str, str]]:
    """Parse UTF-8 SSE across arbitrary byte boundaries, including split CRLF."""
    event = "message"
    data = []
    size = 0
    line = bytearray()
    after_cr = False
    first = True
    async for chunk in response.aiter_bytes():
        # Bound unfinished lines too. aiter_lines() can buffer an unlimited line.
        for part in re.split(b"([\r\n])", chunk):
            if not part:
                continue
            if after_cr and part == b"\n":
                after_cr = False
                continue
            after_cr = part == b"\r"
            size += len(part)
            if size > _MAX_RECORD:
                raise ValueError("SSE record too large")
            if part not in (b"\r", b"\n"):
                line.extend(part)
                continue
            text = line.decode("utf-8-sig" if first else "utf-8")
            first = False
            line.clear()
            if not text:
                if data:
                    yield event or "message", "\n".join(data)
                event, data, size = "message", [], 0
                continue
            key, _, value = text.partition(":")
            if key == "event":
                event = value.removeprefix(" ")
            elif key == "data":
                data.append(value.removeprefix(" "))
    if line or data:
        raise ValueError("Incomplete SSE record")


@asynccontextmanager
async def post_sse(url: str, headers: dict, body: dict, transport: httpx.AsyncBaseTransport | None):
    """Own the request for the lifetime of the generator, including cancellation."""
    try:
        async with httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(90, connect=5),
                                     trust_env=False) as client:
            async with client.stream("POST", url, headers={"Accept": "text/event-stream", **headers},
                                     json=body) as response:
                response.raise_for_status()
                yield iter_sse(response)
    except httpx.HTTPStatusError as exc:
        raise ProviderError(f"Model server returned HTTP {exc.response.status_code}.") from None
    except httpx.TimeoutException:
        raise ProviderError("Model server timed out.") from None
    except (httpx.HTTPError, httpx.InvalidURL):
        raise ProviderError("Cannot reach the model server.") from None
    except (ValueError, KeyError, TypeError, RecursionError):
        raise ProviderError("Invalid response from the model server.") from None


class VisibleText:
    """Withhold possible tag prefixes until the next chunk disambiguates them."""

    _marker = re.compile(r"</?think(?:ing)?>", re.IGNORECASE)
    _prefixes = {tag[:i] for tag in ("<think>", "</think>", "<thinking>", "</thinking>")
                 for i in range(1, len(tag))}

    def __init__(self):
        self.pending = ""
        self.depth = 0

    def feed(self, delta: str) -> str:
        text = self.pending + delta
        self.pending = ""
        output = []
        start = 0
        for match in self._marker.finditer(text):
            if not self.depth:
                output.append(text[start:match.start()])
            self.depth = max(0, self.depth + (-1 if match[0].startswith("</") else 1))
            start = match.end()
        last = text.rfind("<", start)
        if last >= 0 and text[last:].lower() in self._prefixes:
            self.pending = text[last:]
            text = text[:last]
        if not self.depth:
            output.append(text[start:])
        return "".join(output)

    def finish(self) -> str:
        if self.depth:
            raise ValueError("Unclosed reasoning block")
        return self.pending
