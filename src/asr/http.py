"""One synchronous HTTP request per completed utterance or wake prefix."""

import io
import json
import time
import wave

import httpx

from holostark.stt import Detection, IRecognitionProvider, IWakeDetector, Samples
from src.holostark.errors import ProviderError


_RATE = 16_000
_BAD_RESPONSE = "Некорректный ответ сервера голосового ввода."


def _object(pairs):
    # Ambiguous detection flags must never open the microphone gate.
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


class _AudioClient:
    def __init__(self, url: str, api_key: str | None, timeout: float, transport: httpx.BaseTransport | None):
        self._url = url
        self._timeout = timeout
        self._pcm = bytearray()
        headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._client = httpx.Client(headers=headers, timeout=httpx.Timeout(timeout, connect=min(timeout, 5)),
                                    follow_redirects=False, trust_env=False, transport=transport)

    def close(self) -> None:
        self._pcm.clear()
        self._client.close()

    def _append(self, samples: Samples) -> None:
        import numpy as np

        if samples.ndim != 1 or not np.isfinite(samples).all():
            self._pcm.clear()
            raise ProviderError("Проверьте формат входного аудио.")
        pcm = np.rint(np.clip(samples, -1, 1) * 32768).clip(-32768, 32767)
        self._pcm.extend(pcm.astype("<i2").tobytes())

    def _wav(self) -> bytes:
        output = io.BytesIO()
        with wave.open(output, "wb") as stream:
            stream.setparams((1, 2, _RATE, 0, "NONE", ""))
            stream.writeframes(self._pcm)
        self._pcm.clear()
        return output.getvalue()

    def _post(self, limit: int, **kwargs) -> dict:
        deadline = time.monotonic() + self._timeout
        try:
            with self._client.stream("POST", self._url, **kwargs) as response:
                response.raise_for_status()
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ValueError
                body = bytearray()
                for chunk in response.iter_bytes():
                    if time.monotonic() > deadline:
                        raise httpx.TimeoutException("timeout")
                    if len(body) + len(chunk) > limit:
                        raise ValueError
                    body.extend(chunk)
            result = json.loads(body.decode("utf-8"), object_pairs_hook=_object)
            if not isinstance(result, dict) or result.get("error"):
                raise ValueError
            return result
        except httpx.TimeoutException:
            raise ProviderError("Сервер голосового ввода не ответил вовремя.") from None
        except (httpx.HTTPError, httpx.InvalidURL):
            raise ProviderError("Сервер голосового ввода недоступен.") from None
        except (ValueError, RecursionError):
            raise ProviderError(_BAD_RESPONSE) from None


class TranscriptionClient(_AudioClient, IRecognitionProvider):
    """Buffer up to ten minutes of mono 16 kHz audio and transcribe it at finish()."""

    def __init__(self, *, base_url: str, model: str, api_key: str | None = None,
                 language: str | None = None, transport: httpx.BaseTransport | None = None):
        super().__init__(base_url.rstrip("/") + "/audio/transcriptions", api_key, 30, transport)
        self._fields = {"model": model}
        if language:
            self._fields["language"] = language

    def start(self) -> None:
        self._pcm.clear()

    def push(self, samples: Samples) -> str:
        if len(self._pcm) // 2 + len(samples) > 600 * _RATE:
            self._pcm.clear()
            raise ProviderError("Длина записи для распознавания превышает 10 минут.")
        self._append(samples)
        return ""

    def finish(self) -> str:
        if not self._pcm:
            return ""
        files = {"file": ("speech.wav", self._wav(), "audio/wav")}
        text = self._post(1 << 20, data=self._fields, files=files).get("text")
        if not isinstance(text, str):
            raise ProviderError(_BAD_RESPONSE)
        # Escaped lone surrogates are valid to json.loads but break UTF-8 output.
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            raise ProviderError(_BAD_RESPONSE) from None
        return text.strip()


class WakeClient(_AudioClient, IWakeDetector):
    """Send only the first 1.75 seconds as a WAV to the configured detection URL."""

    def __init__(self, *, base_url: str, api_key: str | None = None, transport: httpx.BaseTransport | None = None):
        super().__init__(base_url, api_key, 3, transport)

    def reset(self) -> None:
        self._pcm.clear()

    def push(self, samples: Samples) -> list[Detection]:
        remaining = _RATE * 1750 // 1000 - len(self._pcm) // 2
        if remaining:
            self._append(samples[:remaining])
        return []

    def finish(self) -> list[Detection]:
        count = len(self._pcm) // 2
        if not count:
            return []
        result = self._post(4096, content=self._wav(), headers={"Content-Type": "audio/wav"})
        detected = result.get("detected")
        score = result.get("score", 1.0)
        if not isinstance(detected, bool) or type(score) not in (int, float) or not 0 <= score <= 1:
            raise ProviderError(_BAD_RESPONSE)
        return [Detection(count, float(score))] if detected else []
