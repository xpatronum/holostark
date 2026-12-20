"""No TTS server or model required."""
import asyncio
import re
from threading import Event

import pytest
from fastapi.testclient import TestClient

from src.holostark.app import create_app
from src.holostark.errors import ProviderError
from src.holostark.warmup import VoiceWarmup
from src.tts.streaming import Drama3Provider


@pytest.fixture(autouse=True)
def local_voice(monkeypatch):
    monkeypatch.setenv("HOLOSTARK_AUTO_WARMUP", "on")
    monkeypatch.setenv("HOLOSTARK_DRAMA3_BASE_URL", "http://127.0.0.1:18095/v1")
    monkeypatch.setenv("HOLOSTARK_DRAMA3_MODEL", "drama-3")

    async def blocked(*args):
        pytest.fail("Unexpected synthesis")
        yield b""

    monkeypatch.setattr(Drama3Provider, "stream", blocked)


def test_skip_external_custom_and_disabled(monkeypatch):
    class Plugin(Drama3Provider):
        pass

    w = VoiceWarmup()
    remote = Drama3Provider()
    remote.base_url = "https://127.0.0.1:18095@remote.invalid/v1"
    for voice in (None, remote, Plugin()):
        w.start(voice)
        assert w.task is None and w.for_playback(voice) is voice
    monkeypatch.setenv("HOLOSTARK_AUTO_WARMUP", "off")
    w = VoiceWarmup()
    voice = Drama3Provider()
    w.start(voice)
    assert w.task is None and w.for_playback(voice) is voice


def test_single_job_retry_ttl_and_manual_refresh(monkeypatch):
    calls = []

    async def stream(self, text):
        calls.append(text)
        if len(calls) == 1:
            raise ProviderError("starting")
        yield b"ok"

    monkeypatch.setattr(Drama3Provider, "stream", stream)

    async def check():
        w = VoiceWarmup()
        w.retry_delays = (0, 0)
        voice = Drama3Provider()
        w.start(voice)
        job = w.task
        w.start(Drama3Provider())
        assert w.busy and w.task is job
        await job
        w.start(voice)
        assert w.status == "ready" and not w.busy and len(calls) == 2
        w.ready_until = 0
        await w.run(voice)
        w.start(voice)
        assert not w.busy and len(calls) == 3
        w.ready_until = 0
        assert w.status == "idle"
        w.for_playback(voice).begin_turn()
        assert w.status == "warming"
        await w.task
        assert len(calls) == 4

    asyncio.run(check())


def test_playback_preempts_warmup_and_refreshes_idle_timeout(monkeypatch):
    async def check():
        entered, stopped = asyncio.Event(), asyncio.Event()

        async def stream(self, text):
            if text == "reply":
                assert stopped.is_set()
                yield b"ok"
            else:
                entered.set()
                try:
                    await asyncio.sleep(90)
                finally:
                    stopped.set()

        monkeypatch.setattr(Drama3Provider, "stream", stream)
        w = VoiceWarmup()
        voice = Drama3Provider()
        w.start(voice)
        await asyncio.wait_for(entered.wait(), 1)
        playback = w.for_playback(voice)
        assert playback.sample_rate == voice.sample_rate
        async with asyncio.timeout(1):
            assert [b async for b in playback.stream("reply")] == [b"ok"]
        w.start(voice)
        assert not w.busy and not w.playing and stopped.is_set()

    asyncio.run(check())


def test_authenticated_local_console_triggers_warmup_and_shutdown_closes_it(monkeypatch):
    entered, closed = Event(), Event()

    async def stream(self, text):
        entered.set()
        try:
            await asyncio.sleep(90)
        finally:
            closed.set()
        yield b"unused"

    monkeypatch.setattr(Drama3Provider, "stream", stream)
    monkeypatch.setenv("HOLOSTARK_MIC", "off")
    monkeypatch.delenv("HOLOSTARK_CONFIG", raising=False)
    monkeypatch.delenv("HOLOSTARK_PLUGINS", raising=False)
    url = "http://127.0.0.1:8097"
    with TestClient(create_app(native=False), base_url=url) as c:
        token = re.search('name="voice-token" content="([^"]+)', c.get("/").text)[1]
        assert not entered.is_set()
        with c.websocket_connect("ws://127.0.0.1:8097/dialogue", headers={"origin": url}) as ws:
            ws.send_json(dict(token=token, speech="drama3"))
            assert ws.receive_json()["type"] == "ready"
            assert entered.wait(1)
            assert c.post("/api/warmup", headers={"X-Voice-Token": token}).status_code == 409
    assert closed.is_set()
