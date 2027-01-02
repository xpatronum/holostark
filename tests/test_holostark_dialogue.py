"""Loopback integration tests. No real providers, devices, accounts or profile files."""
import asyncio
import json
import re
import sys
import types

from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from holostark import app as live
from holostark.conversation import Phrases
from holostark.errors import ProviderError
from holostark.llm.mask import ITextProvider
from holostark.tts.mask import ISpeechProvider
from holostark.registry import Registry, build_registry

BASE = "http://127.0.0.1:8097"
WS = "ws://127.0.0.1:8097/dialogue"


def speech_configuration(enabled):
    tts = dict(provider="openai_compatible", base_url="https://example.invalid/v1",
               model="chosen", voice="sample", sample_rate=24000)
    return live.ConsoleConfig(voice={"tts": tts if enabled else None})


@pytest.mark.parametrize("configured", [True, False])
def test_default_speech_without_microphone(monkeypatch, configured):
    monkeypatch.setenv("HOLOSTARK_MIC", "off")
    app = live.create_app(native=False, console_config=speech_configuration(configured))
    with TestClient(app, base_url=BASE) as client:
        status = client.get("/api/status").json()
        assert status["profile"] is None
        assert status["default_speech"] == ("tts" if configured else "off")
        assert ("tts" in status["providers"]["speech"]) == configured


def test_speech_selection_keeps_plugin_factories_lazy():
    registry = Registry()
    assert registry.default_speech() == "off"
    registry.add("speech", "custom", "Test", lambda: pytest.fail("unexpected provider creation"))
    assert registry.default_speech() == "custom"


def test_plugins(monkeypatch):
    ext = types.SimpleNamespace(register=lambda r: r.add("text", "mine", "My model", Model))
    monkeypatch.setitem(sys.modules, "local_extension", ext)
    monkeypatch.setenv("HOLOSTARK_PLUGINS", "local_extension")
    registry = build_registry()
    assert registry.describe()["text"]["mine"] == "My model"
    assert isinstance(registry.create("text", "mine"), Model)
    with pytest.raises(ValueError):
        ext.register(registry)
    for name in ("local_extension", "../foo", ["mine"]):
        with pytest.raises(ProviderError):
            registry.create("text", name)


def test_chunker():
    p = Phrases()
    assert list(p.push("Добрый")) == []
    assert list(p.push(" вечер. **Сэр**! Ещё")) == ["Добрый вечер.", "Сэр!"]
    assert list(p.push(" текст.\n```py\nfoo()\n```\nГотово", True)) == ["Ещё текст.", "Готово"]
    assert max(map(len, p.push("я" * 800, True))) <= 180


class Model(ITextProvider):
    def __init__(self):
        self.inputs = []
        self.closed = False
        self.heard = asyncio.Event()

    async def stream(self, messages):
        self.inputs.append(messages)
        try:
            if messages[-1]["content"] == "wait":
                yield "Ожидание"
                await asyncio.sleep(90)
            yield "Первая."
            if messages[-1]["content"] == "stream":
                # A non-streaming implementation gets stuck here.
                await asyncio.wait_for(self.heard.wait(), timeout=2)
            yield " Вторая"
        finally:
            self.closed = True


class Voice(ISpeechProvider):
    sample_rate = 44100

    def __init__(self, model):
        self.model = model
        self.phrases = []
        self.fail = False

    async def stream(self, text):
        if self.fail:
            raise OSError("private")
        self.phrases.append(text)
        yield b"\x00\x01"
        self.model.heard.set()
        yield b"\x02\x03"


class Profile:
    def __init__(self, path):
        pass

    def status(self):
        return {"ready": True, "count": 3}


class Input:
    def __init__(self, profile, mode, native, recognizer, *, wake_factory=None, wake_name, minimum_db, stopped):
        assert mode == "dialogue" and not native and wake_name == "Джарвис"
        self.closed = False

    def feed(self, pcm, follow_up=False):
        # Bad wake or identity flags must never route an utterance into the LLM.
        who, text = {1: (False, "Джарвис, посторонний"), 2: (True, "Фильм"),
                     3: (True, "Джарвис, ответь"), 4: (True, "Джарвис, стоп"),
                     5: (True, "Джарвис.")}[pcm[0]]
        return [dict(type="result", matched=who, wake=True, text=text)]

    def close(self):
        self.closed = True


@pytest.fixture
def lab(monkeypatch, tmp_path):
    monkeypatch.setenv("HOLOSTAR_INBOX", str(tmp_path))
    monkeypatch.setattr("holostark.asr.live_signal.Listener", Input)
    monkeypatch.delenv("HOLOSTARK_MIC", raising=False)
    model = Model()
    voice = Voice(model)
    registry = Registry()
    registry.add("text", "codex", "Codex", lambda: model)
    registry.add("speech", "tts", "Voice", lambda: voice)
    registry.add("asr", "stub", "Test", lambda: pytest.fail("Unexpected ASR startup"))
    config = live.ConsoleConfig(voice={"wake_name": "Джарвис"})
    app = live.create_app(tmp_path / "fake", native=False, providers=registry,
                          profile_factory=Profile, console_config=config)
    with TestClient(app, base_url=BASE) as client:
        assert client.get("/api/status").json()["profile"]["ready"]
        token = re.search('name="voice-token" content="([^"]+)', client.get("/").text)[1]
        yield client, token, model, voice


def messages(ws):
    events = []
    for _ in range(24):
        event = ws.receive()
        if event.get("bytes"):
            events.append(event["bytes"])
        else:
            body = json.loads(event["text"])
            events.append(body["type"])
            if body["type"] in ("done", "cancelled", "error"):
                return events
    raise AssertionError("Turn did not end")


def test_dialogue_streams_and_records_only_events(lab, tmp_path):
    client, token, model, voice = lab
    with client.websocket_connect(WS, headers={"origin": BASE}) as ws:
        ws.send_json(dict(token=token))
        assert ws.receive_json()["type"] == "ready"
        ws.send_json(dict(type="ask", text="stream"))
        transcript = messages(ws)
        assert transcript[:6] == ["turn", "delta", "audio", b"\0\1", b"\2\3", "delta"]
        assert transcript[-1] == "done"
        assert voice.phrases == ["Первая.", "Вторая"]
        voice.fail = True
        ws.send_json(dict(type="ask", text="continue"))
        events = messages(ws)
        assert "speech_error" in events and events[-1] == "done"
        assert model.inputs[-1][-2]["content"] == "Первая. Вторая"
        ws.send_json(dict(type="reset"))
        assert ws.receive_json()["type"] == "cancelled"
        ws.send_json(dict(type="ask", text="new"))
        assert messages(ws)[-1] == "done"
        assert len(model.inputs[-1]) == 2
    records = [json.loads(p.read_text()) for p in tmp_path.glob("*.json")]
    assert len(records) == 6 and all(set(r) == {"source","id","thread","event","at"} for r in records)


def test_reject_invalid_clients_and_providers(lab):
    client, token, model, voice = lab
    for headers in ({}, {"origin": "http://other.invalid"}):
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(WS, headers=headers):
                pass
    with client.websocket_connect(WS, headers={"origin": BASE}) as ws:
        ws.send_json({"token": "wrong"})
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    with client.websocket_connect(WS, headers={"origin": BASE}) as ws:
        ws.send_json(dict(token=token, text="unregistered"))
        assert ws.receive_json()["type"] == "error"
    assert not model.inputs and not voice.phrases
    assert client.post("/api/warmup").status_code == 403
    assert client.post("/api/warmup", headers={"X-Voice-Token": token}).status_code == 200
    assert len(voice.phrases) == 1


def test_cancel_before_next_turn_and_continue_listening(lab):
    client, token, model, voice = lab
    with client.websocket_connect(WS, headers={"origin": BASE}) as ws:
        ws.send_json(dict(token=token, speech="off"))
        assert ws.receive_json()["type"] == "ready"
        ws.send_json(dict(type="mic", source="browser"))
        assert ws.receive_json()["type"] == "listening"
        assert client.get("/api/status").json()["busy"]
        ws.send_bytes(bytes([1,0]))
        for n in (2, 3):
            ws.send_bytes(bytes([n,0]))
            event = ws.receive_json()
            assert event["type"] == "result" and event["matched"]
        assert messages(ws) == ["turn", "delta", "delta", "text_done", "done"]
        assert len(model.inputs) == 1 and model.inputs[0][-1]["content"] == "Джарвис, ответь"
        model.closed = False
        ws.send_json(dict(type="ask", text="wait"))
        assert ws.receive_json()["type"] == "turn"
        assert ws.receive_json()["type"] == "delta"
        ws.send_bytes(bytes([4,0]))
        assert ws.receive_json()["type"] == "result"
        assert ws.receive_json()["type"] == "cancelled"
        assert model.closed and not voice.phrases
        ws.send_json(dict(type="ask", text="resume"))
        assert messages(ws)[-1] == "done"
        assert all(m["content"] != "wait" for m in model.inputs[-1])
        assert len(model.inputs[-1]) == 4
        ws.send_json(dict(type="mute"))
        assert ws.receive_json()["type"] == "muted"
        assert not client.get("/api/status").json()["busy"]


@pytest.mark.parametrize("with_tts", [False, True])
def test_third_party_factory_selected_by_id_for_warmup_and_playback(tmp_path, monkeypatch, voice_packages, with_tts):
    """A plugin works without edits to the app, UI, dialogue or built-in providers."""
    voice_packages()
    monkeypatch.setenv("HOLOSTARK_MIC", "off")
    monkeypatch.setenv("HOLOSTAR_INBOX", str(tmp_path))
    monkeypatch.setenv("HOLOSTARK_PLUGINS", "custom_providers")
    monkeypatch.syspath_prepend(str(tmp_path))
    (tmp_path / "custom_providers.py").write_text("""
from holostark.llm.mask import ITextProvider
from holostark.tts.mask import ISpeechProvider


class Text(ITextProvider):
    async def stream(self, messages):
        yield "Hello."


class Speech(ISpeechProvider):
    sample_rate = 16000

    async def stream(self, text):
        yield bytes((7, 9))


def register(registry):
    registry.add("text", "mytext", "Demo", Text)
    registry.add("speech", "myspeech", "16 kHz", Speech)
""")
    try:
        app = live.create_app(native=False, console_config=speech_configuration(with_tts))
        with TestClient(app, base_url=BASE) as client:
            token = re.search('name="voice-token" content="([^"]+)', client.get("/").text)[1]
            providers = client.get("/api/status").json()["providers"]
            assert set(providers["speech"]) == ({"tts", "myspeech"} if with_tts else {"myspeech"})
            assert set(providers["text"]) == {"codex", "mytext"}
            assert client.post("/api/warmup?speech=myspeech", headers={"X-Voice-Token": token}).is_success
            with client.websocket_connect(WS, headers={"origin": BASE}) as ws:
                ws.send_json(dict(token=token, text="mytext", speech="myspeech"))
                assert ws.receive_json()["type"] == "ready"
                ws.send_json(dict(type="ask", text="test"))
                events = messages(ws)
                assert "audio" in events and bytes((7, 9)) in events and events[-1] == "done"
    finally:
        sys.modules.pop("custom_providers", None)


def test_reject_provider_type_mismatch_and_invalid_pcm_rate():
    registry = Registry()
    registry.add("speech", "bad", "Wrong type", Model)

    class Invalid(Voice):
        sample_rate = 0

    registry.add("speech", "invalid", "Wrong rate", lambda: Invalid(Model()))
    for key in ("bad", "invalid"):
        with pytest.raises(ProviderError):
            registry.create("speech", key)


def test_audio_provider_switch_keeps_context_and_rejects_invalid_changes(lab):
    client, token, model, voice = lab
    registry = client.app.state.providers
    registry.add("asr", "other", "Another", lambda: pytest.fail("Unexpected ASR startup"))
    with client.websocket_connect(WS, headers={"origin": BASE}) as ws:
        ws.send_json(dict(token=token, speech="off"))
        assert ws.receive_json()["type"] == "ready"
        ws.send_json(dict(type="ask", text="first"))
        assert "audio" not in messages(ws)
        for kind, key in [("speech", "tts"), ("asr", "other")]:
            switch = dict(type="provider", kind=kind, key=key)
            ws.send_json(switch)
            assert ws.receive_json() == switch
        for kind, key in [("harness", "codex"), ("speech", "unknown"), ("asr", [])]:
            ws.send_json(dict(type="provider", kind=kind, key=key))
            assert ws.receive_json()["message"]
        ws.send_json(dict(type="ask", text="second"))
        assert "audio" in messages(ws)
        assert model.inputs[-1][1]["content"] == "first"
        ws.send_json(dict(type="ask", text="wait"))
        assert ws.receive_json()["type"] == "turn"
        assert ws.receive_json()["type"] == "delta"
        ws.send_json(dict(type="provider", kind="speech", key="off"))
        assert ws.receive_json()["message"]
        ws.send_json(dict(type="cancel"))
        assert ws.receive_json()["type"] == "cancelled"
        ws.send_json(dict(type="provider", kind="speech", key="off"))
        assert ws.receive_json()["key"] == "off"
        ws.send_json(dict(type="ask", text="third"))
        assert "audio" not in messages(ws)
        assert [m["content"] for m in model.inputs[-1][1::2]] == ["first", "second", "third"]


def test_wake_acknowledgement_speaks_without_harness_or_history(lab):
    client, token, model, voice = lab
    with client.websocket_connect(WS, headers={"origin": BASE}) as ws:
        ws.send_json(dict(token=token, speech="tts"))
        assert ws.receive_json()["type"] == "ready"
        ws.send_json(dict(type="mic", source="browser"))
        assert ws.receive_json()["type"] == "listening"
        ws.send_bytes(bytes([5, 0]))
        event = ws.receive_json()
        assert event["awaiting_command"] and event["follow_up_seconds"] == 180
        events = messages(ws)
        assert events[:2] == ["turn", "delta"] and events[-1] == "done"
        assert "audio" in events and b"".join(e for e in events if isinstance(e, bytes)) == bytes(range(4))
        assert voice.phrases == ["Слушаю, сэр."] and not model.inputs
        ws.send_json(dict(type="ask", text="следующая команда"))
        assert messages(ws)[-1] == "done"
        assert len(model.inputs[0]) == 2 and model.inputs[0][-1]["content"] == "следующая команда"


def test_rolling_window_name_alone_expiry_and_stop(lab, monkeypatch):
    from holostark.conversation import DialogueWindow

    time = [100.0]
    monkeypatch.setattr("holostark.conversation.DialogueWindow",
                        lambda seconds: DialogueWindow(seconds, lambda: time[0]))
    seen = []

    def feed(self, data, follow_up=False):
        seen.append(follow_up)
        text = {1: "Джарвис", 2: "Посмотри журнал", 3: "Стоп", 4: "Посторонний"}[data[0]]
        # An unsolicited follow_up flag alone cannot authorize an inactive session.
        return [dict(type="result", matched=data[0] != 4, wake=data[0] == 1, text=text, follow_up=True)]

    monkeypatch.setattr(Input, "feed", feed)
    client, token, model, voice = lab
    with client.websocket_connect(WS, headers={"origin": BASE}) as ws:
        ws.send_json(dict(token=token, speech="off", follow_up=True))
        assert ws.receive_json()["type"] == "ready"

        def start():
            ws.send_json(dict(type="mic", source="browser", follow_up=True))
            assert ws.receive_json() == {"type": "listening", "seconds": None}

        def speak(n, reply="Слушаю, сэр."):
            ws.send_bytes(bytes([n, 0]))
            event = ws.receive_json()
            if n == 1:
                assert ws.receive_json()["type"] == "turn"
                assert ws.receive_json()["text"] == reply
                assert ws.receive_json()["type"] == "text_done"
                assert ws.receive_json()["type"] == "done"
            return event

        start()
        assert not speak(2)["follow_up"]
        assert speak(1)["awaiting_command"]
        assert not model.inputs
        time[0] += 145
        ws.send_bytes(bytes([4, 0]))
        assert speak(2)["follow_up"]
        assert messages(ws)[-1] == "done"
        assert model.inputs[-1][-1]["content"] == "Посмотри журнал"
        time[0] += 179
        assert speak(2)["follow_up"]
        assert messages(ws)[-1] == "done"
        time[0] += 180
        assert not speak(2)["follow_up"]
        assert not seen[-1]
        assert speak(1, "Слушаю.")["awaiting_command"]
        assert speak(3)["follow_up_seconds"] == 0
        assert ws.receive_json()["type"] == "cancelled"
        assert not speak(2)["follow_up"]
        assert speak(1, "Слушаю.")["awaiting_command"]
        ws.send_json({"type": "reset"})
        assert ws.receive_json()["type"] == "cancelled"
        assert not speak(2)["follow_up"]
        assert speak(1)["awaiting_command"]
        ws.send_json({"type": "mute"})
        assert ws.receive_json()["type"] == "muted"
        start()
        assert not speak(2)["follow_up"]
        assert len(model.inputs) == 2


@pytest.mark.parametrize("pause", ["Джарвис!", "Подожди.", "Джарвис, остановись, пожалуйста!", "Стоп-стоп!"])
def test_voice_pause_is_silent_and_next_question_does_not_need_a_name(lab, monkeypatch, pause):
    client, token, model, voice = lab

    def feed(self, data, follow_up=False):
        text = {1: "Джарвис", 2: "wait", 3: pause, 4: "Стоп, а почему так?", 5: "Хватит"}[data[0]]
        return [dict(type="result", matched=data[0] != 5, wake=text.startswith("Джарвис"),
                     follow_up=follow_up, text=text)]

    monkeypatch.setattr(Input, "feed", feed)
    with client.websocket_connect(WS, headers={"origin": BASE}) as ws:
        ws.send_json(dict(token=token, speech="tts"))
        assert ws.receive_json()["type"] == "ready"
        ws.send_json(dict(type="mic", source="browser"))
        assert ws.receive_json()["type"] == "listening"
        ws.send_bytes(bytes([1, 0]))
        assert ws.receive_json()["awaiting_command"]
        assert messages(ws)[-1] == "done"
        ws.send_bytes(bytes([2, 0]))
        assert ws.receive_json()["follow_up"]
        assert ws.receive_json()["type"] == "turn"
        assert ws.receive_json()["type"] == "delta"
        ws.send_bytes(bytes([5, 0]))  # An unmatched speaker cannot interrupt.
        ws.send_bytes(bytes([3, 0]))
        assert ws.receive_json()["text"] == pause
        assert ws.receive_json() == {"type": "cancelled", "follow_up_seconds": 180}
        assert voice.phrases == ["Слушаю, сэр."] and model.closed
        ws.send_bytes(bytes([4, 0]))
        assert ws.receive_json()["follow_up"]
        assert messages(ws)[-1] == "done"
        assert [m[-1]["content"] for m in model.inputs] == ["wait", "Стоп, а почему так?"]
        assert len(model.inputs[-1]) == 2
        assert voice.phrases[1:] == ["Первая.", "Вторая"]


def test_failed_speech_factory_keeps_the_dialogue_and_existing_voice(lab):
    client, token, model, voice = lab

    def unavailable():
        raise RuntimeError("private-key")

    client.app.state.providers.add("speech", "down", "Unavailable", unavailable)
    with client.websocket_connect(WS, headers={"origin": BASE}) as ws:
        ws.send_json(dict(token=token, speech="down"))
        ready = ws.receive_json()
        assert ready["type"] == "ready" and ready["speech"] == "off"
        assert ready["message"] and "private-key" not in str(ready)
        ws.send_json(dict(type="ask", text="one"))
        events = messages(ws)
        assert events[-1] == "done" and "audio" not in events
        ws.send_json(dict(type="provider", kind="speech", key="tts"))
        assert ws.receive_json()["key"] == "tts"
        ws.send_json(dict(type="provider", kind="speech", key="down"))
        failure = ws.receive_json()
        assert failure["type"] == "provider" and "private-key" not in str(failure)
        ws.send_json(dict(type="ask", text="two"))
        assert "audio" in messages(ws)
        assert any(m["content"] == "one" for m in model.inputs[-1])
    response = client.post("/api/warmup?speech=down", headers={"X-Voice-Token": token})
    assert response.status_code == 503 and "private-key" not in response.text
