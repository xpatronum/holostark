"""Synthetic speech input. Each test owns a mock service and never touches a microphone."""

from contextlib import closing
from email import policy
from email.parser import BytesParser
import io
import wave

import httpx
import numpy as np
import pytest

from holostark.stt import Detection
from holostark.asr.http import TranscriptionClient, WakeClient
from holostark.errors import ProviderError


URL = "https://private.invalid/v1/"
AUDIO = np.array([-1, -0.5, 0, 0.5, 1], dtype=np.float32)


def read_wav(data):
    with wave.open(io.BytesIO(data), "rb") as wav:
        assert wav.getparams()[:3] == (1, 2, 16_000)
        return np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")


def multipart(request):
    headers = ("Content-Type: " + request.headers["Content-Type"] + "\r\n\r\n").encode()
    message = BytesParser(policy=policy.default).parsebytes(headers + request.content)
    assert message.get_content_type() == "multipart/form-data"
    fields = {p.get_param("name", header="content-disposition"): p for p in message.iter_parts()}
    assert fields["file"].get_content_type() == "audio/wav"
    assert fields["file"].get_filename() == "speech.wav"
    return {name: part.get_payload(decode=True) for name, part in fields.items()}


@pytest.mark.parametrize("language", [None, "ru"])
def test_transcription_is_a_single_wav_upload_on_finish(language):
    requests = []

    def serve(request):
        requests.append(request)
        return httpx.Response(200, json={"text": " Привет! "})

    with closing(TranscriptionClient(base_url=URL, model="local", language=language, api_key="secret",
                                     transport=httpx.MockTransport(serve))) as client:
        client.start()
        assert client.finish() == ""
        client.start_verified()
        client.push(AUDIO)
        client.start_follow_up()  # A new command discards any unfinished recording.
        first = AUDIO[:2].copy()
        assert client.push(first) == ""
        first[:] = 1  # The recording device can reuse its buffers.
        assert client.push(AUDIO[2:]) == ""
        assert not requests
        assert client.finish() == "Привет!"
        assert client.finish() == ""
        client.start()
        client.push(AUDIO)
    request, = requests
    assert request.method == "POST"
    assert str(request.url) == URL + "audio/transcriptions"
    assert request.headers["authorization"] == "Bearer secret"
    fields = multipart(request)
    np.testing.assert_array_equal(read_wav(fields.pop("file")), [-32768, -16384, 0, 16384, 32767])
    assert fields == ({"model": b"local", "language": b"ru"} if language else {"model": b"local"})


@pytest.mark.parametrize("reply, score", [
    ({"detected": False}, None),
    ({"detected": True}, 1.0),
    ({"detected": True, "score": 0.86}, 0.86),
])
def test_wake_limits_audio_and_uses_exact_path(reply, score):
    requests = []

    def serve(request):
        requests.append(request)
        return httpx.Response(200, json=reply)

    with closing(WakeClient(base_url=URL, transport=httpx.MockTransport(serve))) as client:
        client.reset()
        assert client.finish() == []
        client.push(AUDIO)
        client.reset()
        assert client.push(np.zeros(27_998, dtype=np.float32)) == []
        assert client.push(AUDIO) == []
        client.push(AUDIO)
        assert not requests
        assert client.finish() == ([] if score is None else [Detection(28_000, score)])
        assert client.finish() == []
        client.push(AUDIO)
    request, = requests
    assert request.method == "POST"
    assert str(request.url) == URL
    assert "authorization" not in request.headers
    assert request.headers["content-type"] == "audio/wav"
    pcm = read_wav(request.content)
    assert len(pcm) == 28_000
    assert not np.any(pcm[:-2])
    np.testing.assert_array_equal(pcm[-2:], [-32768, -16384])


@pytest.mark.parametrize("bad_audio", [
    np.zeros((2, 2), dtype=np.float32),
    np.array([np.nan], dtype=np.float32),
    np.broadcast_to(np.float32(0), (600 * 16_000,)),
])
def test_invalid_or_overlong_recording_discards_utterance(bad_audio):
    transport = httpx.MockTransport(lambda _: pytest.fail("unexpected request"))
    with closing(TranscriptionClient(base_url=URL, model="local", transport=transport)) as client:
        client.start()
        client.push(AUDIO)
        with pytest.raises(ProviderError):
            client.push(bad_audio)
        assert client.finish() == ""


@pytest.mark.parametrize("kind,body", [
    ("stt", b"[]"), ("stt", b'{"error":"private","text":"hidden"}'), ("stt", b'{"message":"private"}'),
    ("stt", b'{"text":null}'), ("stt", b'{"text":"\xff"}'),
    ("stt", br'{"text":"\ud800"}'),
    ("wake", b"{}"), ("wake", b'{"detected":"false"}'), ("wake", b'{"detected":1}'),
    ("wake", b'{"detected":true,"score":1.1}'), ("wake", b'{"detected":true,"score":true}'),
    ("wake", b'{"detected":true,"score":NaN}'), ("wake", b'{"detected":false,"detected":true}'),
])
def test_malformed_provider_data_fails_closed(kind, body):
    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=body))
    client = (TranscriptionClient(base_url=URL, model="local", transport=transport) if kind == "stt"
              else WakeClient(base_url=URL, transport=transport))
    with closing(client):
        client.push(AUDIO)
        with pytest.raises(ProviderError) as err:
            client.finish()
        assert "private" not in str(err.value)
        assert not client.finish()


def test_large_response_stops_stream_early():
    closed = []

    class BrokenResponse(httpx.SyncByteStream):
        def __iter__(self):
            yield b'{"detected":true}'
            yield b" " * 4096
            pytest.fail("read past response budget")

        def close(self):
            closed.append(True)

    transport = httpx.MockTransport(lambda _: httpx.Response(200, stream=BrokenResponse()))
    with closing(WakeClient(base_url=URL, transport=transport)) as client:
        client.push(AUDIO)
        with pytest.raises(ProviderError):
            client.finish()
        assert closed


@pytest.mark.parametrize("failure", ["redirect", "offline", "timeout", "error"])
def test_no_redirect_retry_or_leaked_credentials(failure):
    requests = []

    def serve(request):
        requests.append(request)
        assert request.headers["authorization"] == "Bearer private"
        assert all(0 < n <= 3 for n in request.extensions["timeout"].values())
        if failure == "redirect":
            return httpx.Response(307, headers={"Location": "https://other.invalid"})
        if failure == "offline":
            raise httpx.ConnectError("private", request=request)
        if failure == "timeout":
            raise httpx.ReadTimeout("private", request=request)
        return httpx.Response(401, text="private")

    with closing(WakeClient(base_url=URL, api_key="private", transport=httpx.MockTransport(serve))) as client:
        client.push(AUDIO)
        with pytest.raises(ProviderError) as err:
            client.finish()
        assert "private" not in str(err.value)
        assert client.finish() == []
    assert len(requests) == 1


def test_short_wake_prefix_reused_stream_and_cleanup():
    recordings = []

    class Service(httpx.MockTransport):
        closed = False

        def close(self):
            self.closed = True

    def serve(request):
        recordings.append(read_wav(request.content))
        return httpx.Response(200, json={"detected": True})

    transport = Service(serve)
    with closing(WakeClient(base_url=URL, transport=transport)) as client:
        for i in [3, 5]:
            client.reset()
            client.push(AUDIO[:i])
            assert client.finish() == [Detection(i, 1.0)]
    assert transport.closed
    assert [len(r) for r in recordings] == [3, 5]
