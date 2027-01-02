"""Offline streaming checks for direct LLM providers."""
import asyncio
import json

import httpx
import pytest

from holostark.errors import ProviderError
from holostark.llm.anthropic import AnthropicProvider
from holostark.llm.openai_compatible import OpenAICompatibleProvider
from holostark.llm.sse import iter_sse


MESSAGES = [{"role": "system", "content": "Speak."}, {"role": "user", "content": "Hi"}]
BASE = "http://localhost:8000/v1/"
PROVIDERS = [OpenAICompatibleProvider, AnthropicProvider]


@pytest.fixture
def anyio_backend():
    return "asyncio"


class Chunks(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = False
        self.waiting = asyncio.Event()

    async def __aiter__(self):
        for chunk in self.chunks:
            if chunk is None:
                self.waiting.set()
                await asyncio.sleep(10)
            yield chunk

    async def aclose(self):
        self.closed = True


def client(provider, stream, status=200, **options):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(status, stream=stream)

    return provider(base_url=BASE, model="test", transport=httpx.MockTransport(respond), **options), requests


async def collect(model):
    return "".join([piece async for piece in model.stream(MESSAGES)])


def chat(**delta):
    data = json.dumps({"choices": [{"index": 0, "delta": delta}]})
    return f"data: {data}\n\n".encode()


def anthropic(kind, **kwargs):
    data = json.dumps(dict(type=kind, **kwargs))
    return f"event: {kind}\ndata: {data}\n\n".encode()


@pytest.mark.anyio
async def test_sse_events_across_bytes():
    raw = "\ufeff: ping\r\nevent: hello\r\ndata: hé\r\ndata:  2\r\n\r\ndata: ok\r\r".encode()
    response = httpx.Response(200, stream=Chunks(bytes([b]) for b in raw))
    assert [event async for event in iter_sse(response)] == [("hello", "hé\n 2"), ("message", "ok")]


@pytest.mark.anyio
async def test_local_openai_stream():
    chunks = Chunks([
        chat(role="assistant", reasoning_content="secret"), chat(tool_calls=[{"arguments": "secret"}]),
        chat(content="First. <th"), chat(content="ink>secret</thi"), chat(content="nk>Second."),
        chat(content=" 1 < 3."), b'data: {"choices":[],"usage":{}}\n\ndata: [DONE]\n\n',
    ])
    model, requests = client(OpenAICompatibleProvider, chunks, extra_body={"top_k": 12})
    assert await collect(model) == "First. Second. 1 < 3."
    assert chunks.closed
    request, = requests
    assert request.url == BASE + "chat/completions"
    assert "authorization" not in request.headers
    assert json.loads(request.content) == dict(model="test", messages=MESSAGES, max_tokens=1024, stream=True, top_k=12)


@pytest.mark.parametrize("name", ["tools", "messages", "stream", "model", "functions", "n"])
def test_locked_fields(name):
    with pytest.raises(ValueError):
        OpenAICompatibleProvider(base_url=BASE, model="test", extra_body={name: True})


@pytest.mark.anyio
async def test_anthropic_messages():
    chunks = Chunks([
        anthropic("message_start"), anthropic("ping"),
        anthropic("content_block_delta", delta={"type": "thinking_delta", "thinking": "secret"}),
        anthropic("content_block_start", content_block={"type": "tool_use", "name": "secret"}),
        anthropic("content_block_delta", delta={"type": "input_json_delta", "partial_json": "secret"}),
        anthropic("content_block_start", content_block={"type": "text", "text": "Hi"}),
        anthropic("content_block_delta", delta={"type": "text_delta", "text": "!"}),
        anthropic("message_delta", delta={"stop_reason": "end_turn"}), anthropic("message_stop"),
    ])
    model, requests = client(AnthropicProvider, chunks, api_key="key", max_tokens=87)
    assert await collect(model) == "Hi!"
    request, = requests
    assert request.url == BASE + "messages"
    assert request.headers["x-api-key"] == "key"
    assert json.loads(request.content) == dict(model="test", messages=MESSAGES[1:], system="Speak.",
                                                max_tokens=87, stream=True)


@pytest.mark.anyio
@pytest.mark.parametrize("provider", PROVIDERS)
async def test_delivery_before_eof_and_early_close(provider):
    first = (chat(content="Ready.") if provider == OpenAICompatibleProvider else
             anthropic("content_block_delta", delta={"type": "text_delta", "text": "Ready."}))
    chunks = Chunks([first, None])
    model, _ = client(provider, chunks)
    stream = model.stream(MESSAGES)
    assert await asyncio.wait_for(anext(stream), 1) == "Ready."
    await stream.aclose()
    assert chunks.closed


@pytest.mark.anyio
@pytest.mark.parametrize("provider", PROVIDERS)
async def test_cancel_waiting_for_server(provider):
    chunks = Chunks([None])
    model, _ = client(provider, chunks)
    task = asyncio.create_task(collect(model))
    await asyncio.wait_for(chunks.waiting.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert chunks.closed


@pytest.mark.anyio
@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("status,raw", [
    (401, b"private"), (200, b"data: private\n\n"), (200, b"data: {\"error\":\"private\"}\n\n"),
    (200, b"data: " + b"a" * (1 << 20)), (200, b"data: \xff\n\n"), (200, b""),
])
async def test_errors_are_redacted(provider, status, raw):
    model, _ = client(provider, Chunks([raw]), status=status, api_key="secret-key")
    with pytest.raises(ProviderError) as exc:
        await collect(model)
    assert "private" not in str(exc.value) and "secret-key" not in str(exc.value)


@pytest.mark.anyio
@pytest.mark.parametrize("provider, frames", [
    (OpenAICompatibleProvider, [chat(content="Incomplete"),
                                b'data: {"choices":[{"finish_reason":"length"}]}\n\ndata: [DONE]\n\n']),
    (AnthropicProvider, [anthropic("content_block_delta", delta={"type": "text_delta", "text": "Incomplete"}),
                         anthropic("message_delta", delta={"stop_reason": "max_tokens"}), anthropic("message_stop")]),
])
async def test_token_limit_does_not_commit_an_incomplete_answer(provider, frames):
    model, _ = client(provider, Chunks(frames))
    with pytest.raises(ProviderError):
        await collect(model)


@pytest.mark.anyio
async def test_partial_text_without_done_is_failure():
    model, requests = client(OpenAICompatibleProvider, Chunks([chat(content="incomplete")]), api_key="key")
    with pytest.raises(ProviderError):
        await collect(model)
    assert requests[0].headers["Authorization"] == "Bearer key"
