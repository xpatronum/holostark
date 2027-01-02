"""Exercise speech transports without credentials, model downloads or live requests."""
import asyncio
import json

import httpx
import pytest

from holostark.errors import ProviderError
from holostark.tts.streaming import SpeechClient


pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


class Chunks(httpx.AsyncByteStream):
    def __init__(self, *blocks):
        self.blocks = blocks
        self.closed = False

    async def __aiter__(self):
        for block in self.blocks:
            yield block

    async def aclose(self):
        self.closed = True


def client(handler, *, kind="openai_compatible", fmt="audio", key=None):
    return SpeechClient(type=kind, base_url="https://private.invalid/api/v1/", model="test-model",
                        voice="test-voice", sample_rate=24000, stream_format=fmt, api_key=key,
                        transport=httpx.MockTransport(handler))


async def test_openai_pcm_is_lazy_and_preserves_samples_across_chunks():
    stream = Chunks(b"\x01", b"\x02\x03", b"\x04\x05\x06")
    calls = []

    def serve(request):
        calls.append(request)
        return httpx.Response(200, stream=stream, headers={"Content-Type": "application/octet-stream"})

    provider = client(serve, key="test-key")
    await provider.prepare(("hello",))
    assert not calls
    assert provider.sample_rate == 24000
    assert [b async for b in provider.stream("Привет")] == [b"\x01\x02", b"\x03\x04\x05\x06"]
    assert stream.closed
    request, = calls
    assert request.method == "POST" and request.url.path == "/api/v1/audio/speech"
    assert request.headers["authorization"] == "Bearer test-key"
    assert "xi-api-key" not in request.headers
    assert json.loads(request.content) == {
        "voice": "test-voice", "model": "test-model", "input": "Привет", "response_format": "pcm",
    }


@pytest.mark.parametrize("data", [b"RI", b'{"', b"RIzz", b"\x00" * 22])
async def test_short_pcm_is_sample_aligned_even_if_the_prefix_resembles_a_header(data):
    stream = Chunks(*(bytes([value]) for value in data))
    provider = client(lambda request: httpx.Response(200, stream=stream))
    blocks = [b async for b in provider.stream("Hi")]
    assert all(len(block) % 2 == 0 for block in blocks)
    assert b"".join(blocks) == data


async def test_elevenlabs_requests_raw_pcm_for_the_configured_voice_and_rate():
    def serve(request):
        assert request.method == "POST" and request.url.path == "/api/v1/text-to-speech/test-voice/stream"
        assert dict(request.url.params) == {"output_format": "pcm_24000"}
        assert request.headers["xi-api-key"] == "test-key"
        assert "authorization" not in request.headers
        assert json.loads(request.content) == {"text": "Hi", "model_id": "test-model"}
        return httpx.Response(200, content=b"\x01\x02", headers={"Content-Type": "audio/pcm;rate=24000"})

    provider = client(serve, kind="elevenlabs", key="test-key")
    assert [b async for b in provider.stream("Hi")] == [b"\x01\x02"]


DELTA = b'data: {"type":"speech.audio.delta","audio":"AQI="}\n\n'
DONE = b'data: {"type":"speech.audio.done"}\n\n'


async def test_sse_accepts_split_records_and_split_samples_without_api_key():
    stream = Chunks(DELTA[:11], DELTA[11:], b'event: speech.audio.delta\r', b'\ndata: {"audio":"Aw=="}\r\n\r\n',
                    b'data: {"type":"speech.audio.delta","audio":"BA=="}\n\n', DONE, b'data: [DONE]\n\n')

    def serve(request):
        assert "authorization" not in request.headers
        assert request.headers["accept"] == "text/event-stream"
        assert json.loads(request.content) == {
            "voice": "test-voice", "model": "test-model", "input": "Hi",
            "response_format": "pcm", "stream_format": "sse",
        }
        return httpx.Response(200, stream=stream, headers={"Content-Type": "text/event-stream; charset=utf-8"})

    assert [b async for b in client(serve, fmt="sse").stream("Hi")] == [b"\x01\x02", b"\x03\x04"]
    assert stream.closed


@pytest.mark.parametrize("fmt,mime,chunks", [
    ("audio", "audio/pcm", []),
    ("audio", "audio/pcm", [b"\x01\x02\x03"]),
    ("audio", "application/json", [b'{"error":"private"} ']),
    ("audio", "application/octet-stream", [b"RI", b"FF", b"1234WAVE"]),
    ("audio", "application/octet-stream", [b'{"er', b'ror":"private"} ']),
    ("audio", "audio/wav", [b"1234"]),
    ("audio", "audio/mpeg", [b"1234"]),
    ("sse", "text/event-stream", [DONE]),
    ("sse", "text/event-stream", [DELTA]),
    ("sse", "text/event-stream", [b'data: {"type":"speech.audio.delta","audio":"AA=="}\n\n', DONE]),
    ("sse", "text/event-stream", [b'data: {"type":"speech.audio.delta","audio":"bad!"}\n\n', DONE]),
    ("sse", "text/event-stream", [DELTA, b'event: error\ndata: {"error":"private"}\n\n', DONE]),
    ("sse", "text/event-stream", [DELTA, b"data: " + b"a" * (1 << 20)]),
    ("sse", "text/event-stream", [DELTA, b"data: [DONE]\n\n"]),
    ("sse", "audio/pcm", [DELTA, DONE]),
])
async def test_rejects_malformed_or_truncated_audio(fmt, mime, chunks):
    stream = Chunks(*chunks)

    def serve(request):
        return httpx.Response(200, stream=stream, headers={"Content-Type": mime})

    with pytest.raises(ProviderError) as error:
        async for block in client(serve, fmt=fmt).stream("private"):
            # Only complete samples preceding a broken tail may reach the player.
            assert block == b"\x01\x02"
    assert stream.closed and "private" not in str(error.value)


@pytest.mark.parametrize("failure", [401, 307, httpx.ConnectError, httpx.ReadTimeout])
async def test_transport_errors_expose_no_url_credentials_or_private_text(failure):
    def serve(request):
        if isinstance(failure, int):
            return httpx.Response(failure, content=b"private", headers={"Location": "https://private.invalid/"})
        raise failure("private", request=request)

    with pytest.raises(ProviderError) as error:
        await anext(client(serve, key="private").stream("private"))
    assert "private" not in str(error.value)
    if isinstance(failure, int):
        assert str(failure) in str(error.value)


@pytest.mark.parametrize("fmt", ["audio", "sse"])
async def test_close_after_first_chunk_releases_the_response(fmt):
    stream = Chunks(DELTA if fmt == "sse" else b"\x01\x02", b"ignored")
    output = client(lambda request: httpx.Response(200, stream=stream), fmt=fmt).stream("Hi")
    assert await anext(output) == b"\x01\x02"
    await output.aclose()
    assert stream.closed


@pytest.mark.parametrize("fmt", ["audio", "sse"])
async def test_cancellation_releases_the_response_while_waiting_for_more_audio(fmt):
    waiting = asyncio.Event()

    class Slow(Chunks):
        async def __aiter__(self):
            yield DELTA if fmt == "sse" else b"\x01\x02"
            waiting.set()
            await asyncio.Event().wait()

    stream = Slow()
    output = client(lambda request: httpx.Response(200, stream=stream), fmt=fmt).stream("Hi")
    assert await asyncio.wait_for(anext(output), 1) == b"\x01\x02"
    reading = asyncio.create_task(anext(output))
    await asyncio.wait_for(waiting.wait(), 1)
    reading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reading
    assert stream.closed
