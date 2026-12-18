"""Stream Drama 3 from audio.cpp without loading the local CUDA application."""
import base64
from collections.abc import AsyncIterator
import json
import os

import httpx

from src.holostark.errors import ProviderError
from .mask import ISpeechProvider


async def _events(response: httpx.Response) -> AsyncIterator[dict]:
    """Decode bounded SSE records across transport chunks."""
    event = ""
    lines = []
    size = 0
    async for line in response.aiter_lines():
        if line:
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                size += len(line)
                if size > 2**22:
                    raise ValueError
                lines.append(line[5:].lstrip(" "))
            continue
        if event == "error":
            raise ValueError
        if lines and event in ("", "message", "speech.audio.delta", "speech.audio.done"):
            data = "\n".join(lines)
            if data.strip() == "[DONE]":
                return
            item = json.loads(data)
            if not isinstance(item, dict) or item.get("error"):
                raise ValueError
            yield item
        event, lines, size = "", [], 0


class Drama3Provider(ISpeechProvider):
    sample_rate = 44100

    @staticmethod
    def voice_id() -> str:
        references = os.getenv("DRAMA3_REFERENCES", "0011").split(",")
        default = next((value.strip() for value in references if value.strip()), "0011")
        return os.getenv("HOLOSTARK_DRAMA3_VOICE") or default

    def __init__(self):
        port = os.getenv("DRAMA3_NATIVE_PORT", "18095")
        self.base_url = os.getenv("HOLOSTARK_DRAMA3_BASE_URL", f"http://127.0.0.1:{port}/v1")
        self.model = os.getenv("HOLOSTARK_DRAMA3_MODEL", "drama-3")
        self.voice = self.voice_id()
        self.key = os.getenv("HOLOSTARK_DRAMA3_API_KEY")

    async def stream(self, text: str) -> AsyncIterator[bytes]:
        url = self.base_url.rstrip("/") + "/audio/speech"
        body = dict(model=self.model, input=text, voice=self.voice, seed=3407,
                    response_format="pcm", stream_format="sse")
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        emitted = False
        try:
            timeout = httpx.Timeout(90, connect=5)
            async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                async with client.stream("POST", url, headers=headers, json=body) as response:
                    response.raise_for_status()
                    async for event in _events(response):
                        if event.get("type") == "speech.audio.done" and emitted:
                            return
                        if event.get("type") != "speech.audio.delta":
                            raise ValueError
                        pcm = base64.b64decode(event["audio"], validate=True)
                        if not pcm or len(pcm) % 2:
                            raise ValueError
                        emitted = True
                        yield pcm
        except httpx.HTTPStatusError as exc:
            raise ProviderError(f"Drama 3 вернула HTTP {exc.response.status_code}.") from None
        except httpx.TimeoutException:
            raise ProviderError("Время ожидания Drama 3 истекло.") from None
        except (httpx.HTTPError, httpx.InvalidURL):
            raise ProviderError("Нет соединения с Drama 3. Проверьте адрес сервера.") from None
        except (ValueError, TypeError, KeyError, RecursionError):
            raise ProviderError("Повреждён поток данных Drama 3.") from None
        raise ProviderError("Drama 3 прервала синтез.")
