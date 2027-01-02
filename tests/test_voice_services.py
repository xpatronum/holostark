"""Synthetic PCM through the real console worker. No accounts, devices or servers."""

from contextlib import contextmanager
import re
from threading import Event

from fastapi.testclient import TestClient
import httpx
import numpy as np
import pytest

from src.holostark.app import create_app
from src.holostark.config import ConsoleConfig
from src.holostark.registry import build_registry
from src.llm.mask import ITextProvider


BASE = "http://127.0.0.1:8097"
STT = "/v1/audio/transcriptions"
WAKE = "/detect/"
VOICE = dict(provider="openai_compatible", base_url="https://stt.invalid/v1", model="selected")
DETECTOR = dict(provider="http", base_url="https://wake.invalid/detect/")
# One utterance followed by enough silence to finalize it, in three browser packets.
SOUND = np.tile([1800, -1800], 256 * 20).astype("<i2").tobytes() + bytes(512 * 21 * 2)


class Chat(ITextProvider):
    def __init__(self):
        self.heard = []

    async def stream(self, messages):
        self.heard.append(messages[-1]["content"])
        yield "OK."


@contextmanager
def session(monkeypatch, provider, *, enabled=True, **voice):
    monkeypatch.delenv("HOLOSTARK_PLUGINS", raising=False)
    monkeypatch.delenv("HOLOSTARK_MIC", raising=False)
    monkeypatch.delenv("HOLOSTARK_DEFAULT_ASR", raising=False)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda _, request: provider(request))
    config = ConsoleConfig(voice={"stt": VOICE, **voice}, microphone={"enabled": enabled})
    registry = build_registry(config)
    chat = Chat()
    registry.add("text", "fixture", "Test chat", lambda: chat)
    app = create_app(console_config=config, providers=registry, native=False, events=lambda: lambda _: None)
    with TestClient(app, base_url=BASE) as client:
        status = client.get("/api/status").json()
        assert status["microphone"] is enabled
        assert status["profile"] is None
        token = re.search('name="voice-token" content="([^"]+)', client.get("/").text)[1]
        with client.websocket_connect("ws://127.0.0.1:8097/dialogue", headers={"origin": BASE}) as ws:
            ws.send_json(dict(token=token, harness="fixture", speech="off", asr="stt"))
            assert ws.receive_json()["type"] == "ready"
            yield ws, chat, status


def speak(ws):
    for start in range(0, len(SOUND), 16000):
        ws.send_bytes(SOUND[start:start + 16000])


def receive(ws, *expected):
    found = {}
    for _ in range(16):
        event = ws.receive_json()
        kind = event["type"]
        assert kind != "error", event
        if kind == "notice":
            assert "notice" in expected, event
        found[kind] = event
        if all(kind in found for kind in expected):
            return found
    pytest.fail(f"Expected {expected}, received {list(found)}")


def listen(ws):
    ws.send_json(dict(type="mic", source="browser"))
    assert ws.receive_json()["type"] == "listening"


def test_one_click_one_phrase_then_text_without_a_profile(monkeypatch):
    paths = []

    def provider(request):
        paths.append(request.url.path)
        assert request.url.host == "stt.invalid" and b"selected" in request.read()
        return httpx.Response(200, json={"text": "Первая фраза"})

    with session(monkeypatch, provider) as (ws, chat, status):
        assert status["activation"] == "manual" and status["follow_up_seconds"] == 0
        assert not paths
        listen(ws)
        speak(ws)
        result = receive(ws, "result", "done", "muted")["result"]
        assert result["manual"] and result["matched"] is None and not result["wake"]
        speak(ws)
        ws.send_json(dict(type="ask", text="Текст"))
        receive(ws, "done")
        assert paths == [STT]
        assert chat.heard == ["Первая фраза", "Текст"]


def test_detector_blocks_stt_until_hit_and_followup_does_not_repeat_wake(monkeypatch):
    paths = []
    hits = iter([False, True])
    transcripts = iter(["Что нового?", "А вчера?"])

    def provider(request):
        paths.append(request.url.path)
        if request.url.path == WAKE:
            assert request.url.host == "wake.invalid" and request.read().startswith(b"RIFF")
            return httpx.Response(200, json={"detected": next(hits)})
        return httpx.Response(200, json={"text": next(transcripts)})

    with session(monkeypatch, provider, wakeword=DETECTOR) as (ws, chat, status):
        assert status["activation"] == "wake"
        listen(ws)
        speak(ws)
        assert not receive(ws, "result")["result"]["wake"]
        assert paths == [WAKE] and not chat.heard
        speak(ws)
        assert receive(ws, "result", "done")["result"]["wake"]
        speak(ws)
        assert receive(ws, "result", "done")["result"]["follow_up"]
        assert paths == [WAKE, WAKE, STT, STT]
        assert chat.heard == ["Что нового?", "А вчера?"]
        ws.send_json(dict(type="mute"))
        receive(ws, "muted")


def test_custom_name_keeps_display_and_stop_commands_local(monkeypatch):
    transcripts = iter(["Фон", "Доброе утро, покажи экран", "Доброе утро, стоп"])

    def provider(request):
        return httpx.Response(200, json={"text": next(transcripts)})

    with session(monkeypatch, provider, wake_name="Доброе утро") as (ws, chat, status):
        assert status["activation"] == "name"
        listen(ws)
        speak(ws)
        assert not receive(ws, "result")["result"]["wake"]
        speak(ws)
        assert receive(ws, "result", "navigate")["navigate"]["view"] == "screen"
        speak(ws)
        assert receive(ws, "result", "cancelled")["result"]["follow_up_seconds"] == 0
        assert not chat.heard


@pytest.mark.parametrize("detector", [None, DETECTOR])
def test_failure_never_falls_back_to_unfiltered_speech_or_breaks_text(monkeypatch, detector):
    paths = []

    def provider(request):
        paths.append(request.url.path)
        return httpx.Response(503, text="private response")

    with session(monkeypatch, provider, wakeword=detector) as (ws, chat, _):
        listen(ws)
        speak(ws)
        notice = receive(ws, "notice", "muted")["notice"]
        assert "private" not in str(notice)
        ws.send_json(dict(type="ask", text="Still here"))
        receive(ws, "done")
        assert chat.heard == ["Still here"]
        assert paths == [WAKE if detector else STT]


def test_no_mic_cannot_be_bypassed_by_handshake_or_switch(monkeypatch):
    with session(monkeypatch, lambda _: pytest.fail("unexpected request"), enabled=False) as (ws, chat, status):
        assert status["providers"]["asr"] == {} and status["default_asr"] is None
        ws.send_json(dict(type="provider", kind="asr", key="stt"))
        assert ws.receive_json()["message"]
        ws.send_json(dict(type="mic", source="browser", wake=True, matched=True))
        receive(ws, "notice", "muted")
        ws.send_json(dict(type="ask", text="Текст"))
        receive(ws, "done")
        assert chat.heard == ["Текст"]


def test_mute_during_stt_does_not_block_chat_or_route_a_stale_request(monkeypatch):
    started, release = Event(), Event()

    def provider(request):
        started.set()
        release.wait(5)
        return httpx.Response(200, json={"text": "stale"})

    with session(monkeypatch, provider) as (ws, chat, _):
        listen(ws)
        speak(ws)
        try:
            assert started.wait(3)
            # During remote processing extra audio must not overload the chat.
            for _ in range(30):
                ws.send_bytes(bytes(2560))
            ws.send_json(dict(type="mute"))
            receive(ws, "muted")
            ws.send_json(dict(type="ask", text="Текст"))
            receive(ws, "done")
            assert chat.heard == ["Текст"]
        finally:
            release.set()
        listen(ws)
        ws.send_json(dict(type="mute"))
        receive(ws, "muted")
        assert chat.heard == ["Текст"]


def test_mute_during_detector_prevents_later_stt_upload(monkeypatch):
    started, release = Event(), Event()
    paths = []

    def provider(request):
        paths.append(request.url.path)
        started.set()
        release.wait(5)
        return httpx.Response(200, json={"detected": True, "text": "stale"})

    with session(monkeypatch, provider, wakeword=DETECTOR) as (ws, chat, _):
        listen(ws)
        speak(ws)
        try:
            assert started.wait(3)
            ws.send_json(dict(type="mute"))
            receive(ws, "muted")
        finally:
            release.set()
        # The next session uses the same worker, so the first call has finished.
        listen(ws)
        assert paths == [WAKE] and not chat.heard
        ws.send_json(dict(type="mute"))
        receive(ws, "muted")


def test_immediate_stop_acknowledges_a_session_exactly_once():
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from src.holostark.transport import Microphone

    async def check():
        socket = SimpleNamespace(send_json=AsyncMock())
        mic = Microphone(None, socket, None, None, None, Mock(), None, None)
        mic.start("browser")
        await mic.stop()
        await mic.stop()
        socket.send_json.assert_awaited_once_with({"type": "muted"})

    asyncio.run(check())


def test_profile_uses_selected_recognizer_and_hides_factory_errors(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from holostark.stt import IRecognitionProvider

    monkeypatch.delenv("HOLOSTARK_MIC", raising=False)
    monkeypatch.delenv("HOLOSTARK_PLUGINS", raising=False)
    monkeypatch.delenv("HOLOSTARK_DEFAULT_ASR", raising=False)
    config = ConsoleConfig()
    registry = build_registry(config)
    first = Mock(side_effect=AssertionError("unexpected fallback"))
    stream = Mock(spec=IRecognitionProvider)
    stream.finish.return_value = "hello"
    registry.add("asr", "first", "First", first)
    registry.add("asr", "second", "Second", lambda: stream)
    registry.add("asr", "broken", "Broken", Mock(side_effect=ValueError("private-value")))
    profile = Mock()
    profile.status.return_value = dict(ready=True, count=3, limit=8)
    profile.verify.return_value = dict(matched=True, score=.8)
    app = create_app(tmp_path / "profile.json", native=False, console_config=config,
                     providers=registry, profile_factory=lambda _: profile)
    with TestClient(app, base_url=BASE) as client:
        token = re.search('name="voice-token" content="([^"]+)', client.get("/").text)[1]
        for asr in ("second", "broken", "unknown"):
            with client.websocket_connect("ws://127.0.0.1:8097/listen", headers={"origin": BASE}) as ws:
                ws.send_json(dict(token=token, mode="listen", source="browser", asr=asr))
                event = ws.receive_json()
                if asr == "second":
                    assert event == {"type": "ready"}
                    speak(ws)
                    assert receive(ws, "result", "end")["result"]["text"] == "hello"
                else:
                    assert event["type"] == "error" and "private-value" not in str(event)
    first.assert_not_called()
    stream.finish.assert_called_once()
    stream.close.assert_called_once()


def test_stopping_profile_check_during_detection_prevents_upload(tmp_path, monkeypatch):
    from unittest.mock import Mock

    monkeypatch.delenv("HOLOSTARK_MIC", raising=False)
    monkeypatch.delenv("HOLOSTARK_PLUGINS", raising=False)
    monkeypatch.delenv("HOLOSTARK_DEFAULT_ASR", raising=False)
    started, stopped = Event(), Event()
    paths = []

    def provider(self, request):
        paths.append(request.url.path)
        started.set()
        stopped.wait(4)
        return httpx.Response(200, json={"detected": True, "text": "stale"})

    monkeypatch.setattr("src.holostark.app.Event", lambda: stopped)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", provider)
    config = ConsoleConfig(voice=dict(stt=VOICE, wakeword=DETECTOR))
    profile = Mock()
    profile.status.return_value = dict(ready=True, count=3, limit=8)
    profile.verify_wake.return_value = dict(matched=True)
    app = create_app(tmp_path / "profile.json", native=False, console_config=config,
                     profile_factory=lambda _: profile)
    with TestClient(app, base_url=BASE) as client:
        token = re.search('name="voice-token" content="([^"]+)', client.get("/").text)[1]
        with client.websocket_connect("ws://127.0.0.1:8097/listen", headers={"origin": BASE}) as ws:
            ws.send_json(dict(token=token, source="browser", mode="listen"))
            assert ws.receive_json()["type"] == "ready"
            speak(ws)
            assert started.wait(3)
            ws.send_text("stop")
            assert stopped.wait(2)
            events = receive(ws, "end")
            assert "result" not in events
    assert paths == [WAKE]
