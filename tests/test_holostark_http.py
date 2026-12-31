"""Offline transport tests. The mocked response is delivered in network chunks."""
import asyncio
import json

import httpx
import pytest

from src.holostark.errors import ProviderError
from src.tts.streaming import Drama3Provider


class Chunks(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.read = 0
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            self.read += 1
            yield chunk

    async def aclose(self):
        self.closed = True


@pytest.fixture
def serve(monkeypatch):
    client = httpx.AsyncClient
    for key in ("BASE_URL", "MODEL", "VOICE", "API_KEY"):
        monkeypatch.delenv(f"HOLOSTARK_DRAMA3_{key}", raising=False)
    monkeypatch.delenv("DRAMA3_REFERENCES", raising=False)
    monkeypatch.delenv("DRAMA3_NATIVE_PORT", raising=False)

    def start(*chunks, status=200, mime="text/event-stream"):
        stream = Chunks(chunks)
        requests = []

        def handler(request):
            requests.append(request)
            return httpx.Response(status, headers={"Content-Type": mime}, stream=stream)

        monkeypatch.setattr(httpx, "AsyncClient",
                            lambda **kw: client(transport=httpx.MockTransport(handler), **kw))
        return requests, stream

    return start


DONE = b"data: [DONE]\n\n"
AUDIO = b'data: {"type":"speech.audio.delta","audio":"AQI="}\n\n'


@pytest.mark.parametrize("status,ready", [("ok", True), ("starting", False)])
def test_local_speech_default_checks_health(serve, monkeypatch, status, ready):
    monkeypatch.setenv("DRAMA3_NATIVE_PORT", "19001")

    def health(url, *, timeout, trust_env):
        assert url == "http://127.0.0.1:19001/health"
        assert timeout <= 1 and not trust_env
        return httpx.Response(200, json={"status": status})

    monkeypatch.setattr(httpx, "get", health)
    assert Drama3Provider().available_by_default() is ready


def test_speech_default_handles_offline_local_and_skips_remote_probe(serve, monkeypatch):
    def offline(*args, **kwargs):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx, "get", offline)
    assert not Drama3Provider().available_by_default()
    monkeypatch.setenv("HOLOSTARK_DRAMA3_BASE_URL", "https://remote.invalid/v1")
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: pytest.fail("unexpected remote request"))
    assert Drama3Provider().available_by_default()


def test_drama_audio_chunks_and_voice(serve):
    requests, stream = serve(AUDIO, AUDIO, b'data: {"type":"speech.audio.done"}\n\n', DONE)
    provider = Drama3Provider()
    assert provider.sample_rate == 44100
    assert collect(provider.stream("Привет")) == [b"\x01\x02"] * 2
    assert stream.closed
    assert str(requests[0].url) == "http://127.0.0.1:18095/v1/audio/speech"
    data = json.loads(requests[0].content)
    assert (data["voice"], data["response_format"], data["stream_format"]) == ("0011", "pcm", "sse")


def test_drama_cancel(serve):
    _, stream = serve(AUDIO, AUDIO)

    async def run():
        output = Drama3Provider().stream("Привет")
        assert await anext(output) == b"\x01\x02"
        await output.aclose()

    asyncio.run(run())
    assert stream.read == 1 and stream.closed


def test_only_prepared_local_cues_are_reused_for_the_same_voice(serve, monkeypatch, voice_packages):
    from src.holostark.registry import build_registry

    voice_packages("lab")
    registry = build_registry()
    end = b'data: {"type":"speech.audio.done"}\n\n'
    requests, _ = serve(AUDIO, AUDIO, end)
    phrase = "Секунду."
    asyncio.run(registry.create("speech", "drama3").prepare((phrase, phrase)))
    assert collect(registry.create("speech", "drama3").stream(phrase)) == [b"\x01\x02" * 2]
    assert len(requests) == 1
    for _ in range(2):
        requests, _ = serve(AUDIO, end)
        assert collect(registry.create("speech", "drama3").stream("Ответ.")) == [b"\x01\x02"]
        assert len(requests) == 1
    monkeypatch.setenv("HOLOSTARK_DRAMA3_VOICE", "another")
    requests, _ = serve(AUDIO, end)
    assert collect(registry.create("speech", "drama3").stream(phrase)) == [b"\x01\x02"]
    assert len(requests) == 1
    monkeypatch.setenv("HOLOSTARK_DRAMA3_BASE_URL", "https://remote.invalid/v1")
    asyncio.run(registry.create("speech", "drama3").prepare((phrase,)))
    assert len(requests) == 1


def collect(output):
    async def run():
        return [chunk async for chunk in output]
    return asyncio.run(run())


@pytest.mark.parametrize("chunk", [
    AUDIO,
    b'data: {"type":"speech.audio.delta","audio":"AA=="}\n\n',
    b'data: {"type":"speech.audio.delta","audio":"bad!"}\n\n',
    b'data: {"error":"private"}\n\n',
    b'event: error\ndata: private\n\n',
    DONE,
])
def test_bad_streams(serve, chunk):
    _, stream = serve(chunk)
    with pytest.raises(ProviderError) as error:
        collect(Drama3Provider().stream("test"))
    assert "private" not in str(error.value)
    assert stream.closed


def test_no_credentials_or_server_body_in_errors(serve, monkeypatch):
    monkeypatch.setenv("HOLOSTARK_DRAMA3_BASE_URL", "https://private/path")
    monkeypatch.setenv("HOLOSTARK_DRAMA3_API_KEY", "private")
    serve(b"private", status=401)
    with pytest.raises(ProviderError, match="401") as error:
        collect(Drama3Provider().stream("test"))
    assert "private" not in str(error.value)


def test_reference_and_native_port_match_lab(serve, monkeypatch):
    monkeypatch.setenv("DRAMA3_REFERENCES", "0007,0012")
    monkeypatch.setenv("DRAMA3_NATIVE_PORT", "18101")
    requests, _ = serve(AUDIO, b'data: {"type":"speech.audio.done"}\n\n')
    assert collect(Drama3Provider().stream("Привет")) == [bytes((1, 2))]
    assert requests[0].url.port == 18101
    assert json.loads(requests[0].content)["voice"] == "0007"


@pytest.mark.parametrize("local", [True, False])
def test_drama_connection_hint_is_specific_to_local_endpoint(monkeypatch, local):
    if local:
        monkeypatch.delenv("HOLOSTARK_DRAMA3_BASE_URL", raising=False)
    else:
        monkeypatch.setenv("HOLOSTARK_DRAMA3_BASE_URL", "https://private.invalid/v1")
    client = httpx.AsyncClient

    def refused(request):
        raise httpx.ConnectError("private", request=request)

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(refused), **kw))
    with pytest.raises(ProviderError) as exc:
        collect(Drama3Provider().stream("test"))
    assert ("holostark doctor" in str(exc.value)) is local
    assert "private" not in str(exc.value)
