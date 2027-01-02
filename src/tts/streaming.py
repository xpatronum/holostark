"""HTTP speech clients. The server owns the model, voice assets and runtime."""
import base64
from collections.abc import AsyncIterator
import json

import httpx

from holostark.tts import ISpeechProvider
from src.holostark.errors import ProviderError
from src.llm.sse import iter_sse


_PCM_TYPES = {"application/octet-stream", "audio/pcm", "audio/x-pcm", "audio/raw", "audio/s16le"}
# Reject common containers even when a gateway labels everything as binary.
_HEADERS = (b"RIFF", b"RIFX", b"RF64", b"OggS", b"fLaC", b"ID3", b'{"error"', b'{"detail"', b"<!DO", b"<htm")


async def _deltas(response: httpx.Response) -> AsyncIterator[bytes]:
    """A closed connection does not substitute for the final synthesis event."""
    async for event, raw in iter_sse(response):
        item = json.loads(raw)
        if not isinstance(item, dict) or item.get("error"):
            raise ValueError
        kind = item.get("type", event)
        if event not in ("message", kind):
            raise ValueError
        if kind == "speech.audio.done":
            return
        if kind != "speech.audio.delta" or not item.get("audio"):
            raise ValueError
        yield base64.b64decode(item["audio"], validate=True)
    raise ValueError


async def _pcm(response: httpx.Response, sse: bool) -> AsyncIterator[bytes]:
    media = response.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media and media not in ({"text/event-stream"} if sse else _PCM_TYPES):
        raise ValueError
    chunks = _deltas(response) if sse else response.aiter_bytes()
    pending = b""
    emitted = False
    async for block in chunks:
        data = pending + block
        if not emitted:
            if data.startswith(_HEADERS):
                raise ValueError
            if any(header.startswith(data) for header in _HEADERS):
                pending = data
                continue
        # HTTP chunks and SSE deltas may split a PCM16 sample between bytes.
        end = len(data) - len(data) % 2
        pending = data[end:]
        if end:
            emitted = True
            yield data[:end]
    if len(pending) % 2 or not (emitted or pending):
        raise ValueError
    if pending:  # A short, complete sample that only resembled a container prefix.
        yield pending


class SpeechClient(ISpeechProvider):
    """Stream mono signed PCM16LE on demand. No discovery, warmup or local model."""

    def __init__(self, *, type: str, base_url: str, model: str, voice: str, sample_rate: int,
                 api_key: str | None = None, stream_format: str = "audio",
                 transport: httpx.AsyncBaseTransport | None = None):
        self.sample_rate = sample_rate
        self.transport = transport
        self.sse = stream_format == "sse"
        if type == "elevenlabs" and stream_format == "audio":
            self.url = base_url.rstrip("/") + f"/text-to-speech/{voice}/stream?output_format=pcm_{sample_rate}"
            self.headers = {"xi-api-key": api_key} if api_key else {}
            self.options = {"model_id": model}
            self.input_field = "text"
        elif type == "openai_compatible" and stream_format in ("audio", "sse"):
            self.url = base_url.rstrip("/") + "/audio/speech"
            self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
            self.options = {"model": model, "voice": voice, "response_format": "pcm"}
            self.input_field = "input"
            if self.sse:
                self.headers["Accept"] = "text/event-stream"
                self.options["stream_format"] = "sse"
        else:
            raise ValueError("Unsupported speech protocol or stream format")

    async def stream(self, text: str) -> AsyncIterator[bytes]:
        body = {**self.options, self.input_field: text}
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=httpx.Timeout(90, connect=5),
                                         trust_env=False, follow_redirects=False) as client:
                async with client.stream("POST", self.url, headers=self.headers, json=body) as response:
                    response.raise_for_status()
                    async for block in _pcm(response, self.sse):
                        yield block
        except httpx.HTTPStatusError as exc:
            raise ProviderError(f"Сервер озвучки вернул HTTP {exc.response.status_code}.") from None
        except httpx.TimeoutException:
            raise ProviderError("Сервер озвучки не ответил вовремя.") from None
        except (httpx.HTTPError, httpx.InvalidURL):
            raise ProviderError("Нет соединения с сервером озвучки.") from None
        except (ValueError, KeyError, TypeError, RecursionError):
            raise ProviderError("Некорректный поток аудио от сервера озвучки.") from None
