"""Private, synthetic-only checks for the local microphone service."""

import asyncio
import re
import sys
import types

import numpy as np
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from src.asr import live_signal
from src.asr.capture import capture
from src.holostark import app as live
from src.asr.mask import IRecognitionProvider
from src.asr.live_signal import Listener, PHRASES, canonical_call, is_call, prompt_matches, Echo, MODELS

BASE = "http://127.0.0.1:8097"


@pytest.mark.parametrize("name", [
    "Джарвис", "ДЖОРВИС", "джервис", "джарвес", "Джэрвис", "джарвиз", "Джорвез",
    "джар вис", "джор-вис", "джарвись", "жарвис", "Джавис", "Джаравис", "Jarvis", "Jorvis",
    "Джарус", "ДЖОРУС", "джарвус", "Джаруз",
    "Джарви", "Джерви", "Джарлис", "Джарвиш", "Жарвес", "Джарес", "Жарес",
])
def test_wake_aliases_only_replace_the_initial_name(name):
    assert is_call(name)
    assert canonical_call(f"«{name}, повтори слово джорвис!»") == "«Джарвис, повтори слово джорвис!»"


@pytest.mark.parametrize("text", [
    "", "Покажи Джарвиса", "Эй, Джарвис", "Он сказал Джорвис", "Джарвисов", "Джорвиса",
    "Джар висит", "Джарвис2", "Джордж", "сервис", "жар висел", "Jarvision",
    "Дарвин, расскажи", "Парус", "Джаруса", "Джарусов", "Позови Джарус", "Джарус2",
    "Джарвин", "Джаред", "Жорес", "В Джарви", "Джара за", "В Java",
])
def test_mentions_and_unrelated_words_do_not_wake(text):
    assert not is_call(text)
    assert canonical_call(text) is None


def test_calls_and_prompts():
    assert is_call("Джарвис, проверь связь.")
    assert is_call("Jarvis!")
    for bad in ["Покажи Джарвиса", "Эй, Джарвис", "Джарвисов", ""]:
        assert not is_call(bad)
    assert prompt_matches(PHRASES[0], PHRASES[0].lower().replace("микрофон", ""))
    assert not prompt_matches(PHRASES[0], "Тихо играет фильм.")


@pytest.mark.parametrize("matched,mode,call", [
    (True, "listen", True), (False, "listen", False), (True, "noise", False)
])
def test_final_decision_overrides_preview(matched, mode, call):
    engine = object.__new__(Listener)
    engine.wake = None
    engine.profile = types.SimpleNamespace(verify=lambda _: dict(matched=matched, score=.45))
    engine.mode, engine.done = mode, False
    engine._reset()
    engine.frames = [np.zeros(16000)]
    engine.preview = 0.99
    calls = []
    engine.asr = types.SimpleNamespace(start=lambda: calls.append("start"),
                                       push=lambda _: calls.append("push"),
                                       finish=lambda: calls.append("finish") or "Джарвис, ты меня слышишь?")
    event = engine.finish()
    assert bool(calls) is call
    assert event["wake"] is call
    assert bool(event["text"]) is call
    assert engine.done is call


def test_unverified_followup_never_reaches_recognition(monkeypatch):
    decisions = iter([True, False, True])
    calls = []

    def verify(samples):
        calls.append("verify")
        return dict(matched=next(decisions), score=.5)

    stream = types.SimpleNamespace(
        start_verified=lambda: calls.append("verified"), push=lambda _: calls.append("push"),
        finish=lambda: calls.append("finish") or "Джарвис, стоп", close=lambda: None,
    )
    monkeypatch.setattr(live_signal, "VoiceActivity", lambda: lambda x: float(x[0] != 0))
    listener = Listener(types.SimpleNamespace(verify=verify, preview=lambda _: .99),
                        "dialogue", False, recognizer=lambda: stream)
    block = np.repeat([2000, 0], [40 * 512, 22 * 512]).astype("<i2").tobytes()
    for accepted in (True, False, True):
        calls.clear()
        events = listener.feed(block)
        if accepted:
            assert calls[:2] == ["verify", "verified"] and calls[-1] == "finish"
            assert events[0]["wake"]
        else:
            assert calls == ["verify"]
            assert all(e["type"] == "meter" and not e["text"] for e in events)
    listener.close()


def test_pluggable_stream_keeps_listening_after_verified_command(monkeypatch):
    class Recognition(IRecognitionProvider):
        closed = False

        def start(self):
            self.received = 0

        def push(self, samples):
            self.received += len(samples)
            return "Джарвис"

        def finish(self):
            assert self.received > 0
            return "Джарвис, проверь связь"

        def close(self):
            self.closed = True

    profile = types.SimpleNamespace(verify=lambda _: dict(matched=True, score=.8),
                                    preview=lambda _: .8, status=lambda: dict(threshold=.5))
    monkeypatch.setattr(live_signal, "VoiceActivity", lambda: lambda x: float(x[0] != 0))
    stream = Recognition()
    listener = Listener(profile, "dialogue", False, recognizer=lambda: stream)
    block = np.repeat([2000, 0], [24 * 512, 22 * 512]).astype("<i2").tobytes()
    for _ in range(2):
        command, meter = listener.feed(block)
        assert command["wake"] and not listener.done
        assert meter["type"] == "meter"
    listener.close()
    assert stream.closed


def test_explicit_enrollment_still_transcribes_the_prompt(monkeypatch):
    monkeypatch.setattr(live_signal, "VoiceActivity", lambda: lambda x: float(x[0] != 0))
    profile = types.SimpleNamespace(status=lambda: dict(count=0), enroll=lambda audio: dict(count=1))
    stream = types.SimpleNamespace(start=lambda: None, push=lambda _: "Сегодня",
                                   finish=lambda: PHRASES[0], close=lambda: None)
    listener = Listener(profile, "enroll", False, recognizer=lambda: stream)
    meter, = listener.feed(np.full(40 * 512, 2000, dtype="<i2").tobytes())
    assert meter["text"] == "Сегодня"
    result, = listener.feed(bytes(30 * 512 * 2))
    assert listener.done and result == {"type": "enrolled", "profile": {"count": 1}}
    listener.close()


@pytest.mark.skipif(not (MODELS / "libspeexdsp.so.1").exists(), reason="SpeexDSP is optional")
def test_reference_echo_is_attenuated():
    rng = np.random.default_rng(42)
    playback = rng.normal(0, 1700, 8 * 16000).astype("<i2")
    mic = np.pad(playback, (640, 0))[:len(playback)]
    engine = Echo()
    try:
        stereo = np.column_stack((mic, playback))
        result = np.concatenate([engine.apply(stereo[i:i+1280].tobytes())[0]
                                 for i in range(0, len(mic), 1280)])
        assert np.std(result[-16000:]) < np.std(mic[-16000:] / 32768.0) / 3
    finally:
        engine.close()


def test_windows_pipe_closes_on_interruption():
    async def check():
        cmd = [sys.executable, "-c", "import sys; print('ok',flush=True);sys.stdin.buffer.read()"]
        async with capture(cmd) as stream:
            assert await stream.readline() in (b"ok\n", b"ok\r\n")
        assert stream.at_eof()
    asyncio.run(check())


@pytest.fixture
def lab(tmp_path, monkeypatch):

    class Profile:
        def __init__(self, path):
            self.path = path

        def status(self):
            return dict(count=0, limit=8, ready=False)

        def reset(self):
            return self.status()

    cfg = tmp_path / "voice.yaml"
    cfg.write_text("speaker_verification: true\n")
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(cfg))
    monkeypatch.setenv("HOLOSTARK_MIC", "auto")
    app = live.create_app(tmp_path / "voice.json", native=False, profile_factory=Profile)
    with TestClient(app, base_url=BASE) as client:
        token = re.search('name="voice-token" content="([^"]+)', client.get("/").text)[1]
        yield app, client, token


def test_reject_cross_site_and_unenrolled_capture(lab):
    _, client, token = lab
    assert client.get("/", headers={"host": "malicious.example:8097"}).status_code == 403
    assert client.post("/api/profile", json={"reset": True}).status_code == 403
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("ws://127.0.0.1:8097/listen", headers={"origin": "http://other.example"}):
            pass
    with client.websocket_connect("ws://127.0.0.1:8097/listen", headers={"origin": BASE}) as ws:
        ws.send_json(dict(token=token, source="browser", mode="listen"))
        assert ws.receive_json()["type"] == "error"
    with client.websocket_connect("ws://127.0.0.1:8097/listen", headers={"origin": BASE}) as ws:
        ws.send_json(dict(token="invalid", source="browser", mode="enroll"))
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


def test_single_session_and_native_shutdown(lab, monkeypatch):
    app, client, token = lab
    closed = []

    class Fake:
        def __init__(self, profile, mode, native, *, wake_factory=None):
            self.done = False
            self.native = native

        def feed(self, pcm):
            assert self.native and len(pcm) == 5120
            return [{"type": "meter"}]

        def close(self):
            closed.append(True)

    monkeypatch.setattr(live, "Listener", Fake)
    app.state.command = [sys.executable, "-c", "import sys;sys.stdout.buffer.write(bytes(5120));"
                         "sys.stdout.buffer.flush();sys.stdin.read()"]
    with client.websocket_connect("ws://127.0.0.1:8097/listen", headers={"origin": BASE}) as ws:
        ws.send_json(dict(token=token, source="windows", mode="enroll"))
        assert ws.receive_json()["type"] == "ready"
        assert ws.receive_json()["type"] == "meter"
        assert client.post("/api/profile", headers={"x-voice-token": token}, json={"reset": True}).status_code == 409
        ws.send_text("stop")
        assert ws.receive_json()["type"] == "end"
    assert closed
    assert not client.get("/api/status").json()["busy"]
