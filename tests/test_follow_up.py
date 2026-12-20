"""Authenticated dialogue, real speech boundaries and fully offline providers."""
import asyncio
import json
from contextlib import ExitStack, contextmanager
import re
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from src.asr import live_signal
from src.asr.mask import IRecognitionProvider
from src.holostark import conversation, transport
from src.holostark.app import create_app
from src.holostark.display import HoloStar
from src.holostark.registry import Registry
from src.llm.mask import ITextProvider
from src.tts.mask import ISpeechProvider

BASE = "http://127.0.0.1:8097"
FRAME = live_signal.FRAME
SPEECH = b"\x00\x10" * FRAME * 12
QUIET = bytes(FRAME * 2 * 11)


class Model(ITextProvider):
    def __init__(self):
        self.queries = []

    async def stream(self, messages):
        self.queries.append(messages[-1]["content"])
        if self.queries[-1] == "Ожидание":
            await asyncio.sleep(90)
        yield "Ответ."
        if self.queries[-1] == "Задержка":
            await asyncio.sleep(90)


class Voice(ISpeechProvider):
    sample_rate = 16000

    async def stream(self, text):
        yield bytes(3200)


@pytest.fixture
def session(tmp_path, monkeypatch):
    cfg = tmp_path / "voice.yaml"
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(cfg))
    monkeypatch.setenv("HOLOSTARK_MIC", "on")
    monkeypatch.setattr(live_signal, "VoiceActivity", lambda: lambda frame: float(frame[0] != 0))
    clock = SimpleNamespace(now=100.)
    clock.monotonic = lambda: clock.now
    # Keep asyncio and the TestClient on their real clocks.
    monkeypatch.setattr(transport, "time", clock)
    monkeypatch.setattr(conversation, "time", clock)
    model = Model()
    asr = Mock(spec=IRecognitionProvider)
    asr.push.return_value = ""
    profile = Mock()
    profile.status.return_value = {"ready": True, "threshold": .5}
    profile.verify_follow_up.return_value = {"matched": True}
    profile.verify_wake.return_value = {"matched": True}
    profile.verify.return_value = {"matched": True}
    registry = Registry()
    registry.add("text", "offline", "Test", lambda: model)
    registry.add("speech", "test", "Test", Voice)
    registry.add("asr", "offline", "Test", lambda: asr)

    @contextmanager
    def open_session(seconds=10, verify=False, speech="off", ack=True, display=None):
        cfg.write_text(f"harness: {{type: codex}}\nspeaker_verification: {str(verify).lower()}\n"
                       f"follow_up_seconds: {seconds}\n")
        app = create_app(native=False, providers=registry, events=Mock,
                         profile_factory=lambda path: profile, display_factory=display)
        with TestClient(app, base_url=BASE) as client:
            token = re.search('name="voice-token" content="([^"]+)', client.get("/").text)[1]

            @contextmanager
            def connect():
                with client.websocket_connect("ws://127.0.0.1:8097/dialogue", headers={"origin": BASE}) as ws:
                    ws.send_json(dict(token=token, speech=speech, playback_ack=ack))
                    expect(ws, "ready")
                    ws.send_json(dict(type="mic", source="browser", mic_id="test"))
                    expect(ws, "listening")
                    yield ws

            with ExitStack() as sockets:
                def reconnect():
                    sockets.close()
                    return sockets.enter_context(connect())

                yield SimpleNamespace(ws=reconnect(), asr=asr, clock=clock, profile=profile,
                                      queries=model.queries, reconnect=reconnect)

    return open_session


def expect(ws, kind):
    event = ws.receive_json()
    assert event["type"] == kind, event
    assert "_follow_up" not in event
    assert "_interrupt_id" not in event and "_interrupt_text" not in event
    if kind != "done":
        assert "playback_id" not in event
    return event


def begin(s):
    s.ws.send_bytes(SPEECH)
    assert expect(s.ws, "meter")["speech"]


def finish(s, text, *, discarded=False):
    s.asr.finish.return_value = text
    s.ws.send_bytes(QUIET)
    expect(s.ws, "meter")
    s.ws.send_bytes(QUIET)
    if discarded:
        return expect(s.ws, "meter")
    return expect(s.ws, "result")


def say(s, text):
    begin(s)
    return finish(s, text)


def answer(s, *, typed=False):
    expect(s.ws, "turn")
    # Microphone metering and model output come from separate tasks.
    pending = {"delta", "text_done", "done"}
    if not typed:
        pending.add("meter")
    token = None
    while pending:
        event = s.ws.receive_json()
        pending.remove(event["type"])
        if event["type"] == "done":
            token = event.get("playback_id")
        else:
            assert "playback_id" not in event
    return token


def play(s, token):
    s.ws.send_json(dict(type="played", playback_id=token))
    event = expect(s.ws, "follow_up")
    assert event["seconds"] == 10 and event["mic_id"] == "test"


def ignored(s):
    event = say(s, "Посторонняя речь")
    assert not event["text"] and not event["wake"] and not event.get("follow_up")
    expect(s.ws, "meter")


def first(s):
    assert say(s, "Джарвис, привет")["wake"]
    token = answer(s)
    assert token
    return token


def test_playback_ack_is_one_use_and_each_voice_answer_renews_window(session):
    with session() as s:
        ignored(s)
        token = first(s)
        s.clock.now += 60
        s.ws.send_json(dict(type="played", playback_id="wrong"))
        ignored(s)
        play(s, token)
        s.clock.now += 9
        s.ws.send_json(dict(type="played", playback_id=token))
        event = say(s, "А завтра?")
        assert event["follow_up"] and not event["wake"]
        second = answer(s)
        assert second and second != token
        s.ws.send_json(dict(type="played", playback_id=token))
        ignored(s)
        play(s, second)
        s.clock.now += 9
        assert say(s, "А послезавтра?")["follow_up"]
        play(s, answer(s))
        assert s.queries == ["Джарвис, привет", "А завтра?", "А послезавтра?"]
        s.clock.now += 10
        ignored(s)


def test_onset_decides_eligibility_even_if_asr_finishes_after_expiry(session):
    with session() as s:
        token = first(s)
        begin(s)
        play(s, token)
        assert not finish(s, "Фильм до окончания ответа")["text"]
        expect(s.ws, "meter")
        s.clock.now += 9
        begin(s)
        s.clock.now += 5
        assert finish(s, "Длинный вопрос")["follow_up"]
        assert answer(s)
        assert s.queries[-1] == "Длинный вопрос"


@pytest.mark.parametrize("kind", ["cancel", "reset", "ask"])
def test_clear_during_speech_discards_unfinished_transcript(session, kind):
    with session() as s:
        token = first(s)
        play(s, token)
        begin(s)
        s.ws.send_json(dict(type=kind, text="Печатный вопрос"))
        if kind == "ask":
            assert answer(s, typed=True) is None
        else:
            expect(s.ws, "cancelled")
        finish(s, "Частная речь", discarded=True)
        s.ws.send_json(dict(type="played", playback_id=token))
        ignored(s)
        assert "Частная речь" not in s.queries


def test_bare_name_opens_after_cue_and_spoken_stop_closes(session):
    with session() as s:
        assert say(s, "Джарус!")["wake"]
        play(s, answer(s))
        assert say(s, "Стоп.")["follow_up"]
        expect(s.ws, "cancelled")
        expect(s.ws, "meter")
        ignored(s)
        assert not s.queries


@pytest.mark.parametrize("verify", [False, True])
def test_stop_can_interrupt_generation_without_a_wake_word_or_window(session, verify):
    with session(seconds=0, verify=verify) as s:
        s.ws.send_json(dict(type="ask", text="Задержка"))
        expect(s.ws, "turn")
        expect(s.ws, "delta")
        if verify:
            s.profile.verify.return_value = {"matched": False}
            begin(s)
            finish(s, "Стоп!", discarded=True)
            s.profile.verify.return_value = {"matched": True}
        else:
            assert not say(s, "Стоп, проверь ещё раз.")["text"]
            expect(s.ws, "meter")
        result = say(s, "Стоп!")
        assert not result["wake"]
        if not verify:
            assert not result["text"]
        expect(s.ws, "cancelled")
        expect(s.ws, "meter")
        idle = say(s, "Стоп!")
        assert not idle["wake"] and not idle.get("follow_up")
        expect(s.ws, "meter")
        assert s.queries == ["Задержка"]


@pytest.mark.parametrize("stop", ["Стоп", "Джарвис, стоп!"])
def test_late_stop_does_not_cancel_next_turn(session, stop):
    with session() as s:
        for i in range(2):
            s.ws.send_json(dict(type="ask", text="Задержка"))
            expect(s.ws, "turn")
            expect(s.ws, "delta")
            if i == 0:
                begin(s)
        finish(s, stop, discarded=True)
        say(s, "Стоп-стоп!")
        expect(s.ws, "cancelled")
        expect(s.ws, "meter")


def test_speaker_verification_still_applies_to_follow_up(session):
    with session(verify=True) as s:
        play(s, first(s))
        s.profile.verify_follow_up.return_value = {"matched": False}
        begin(s)
        finish(s, "Мой вопрос", discarded=True)
        s.profile.verify_follow_up.return_value = {"matched": True}
        assert say(s, "Мой вопрос")["follow_up"]
        assert answer(s)
        assert s.queries == ["Джарвис, привет", "Мой вопрос"]


def test_disabling_follow_up_preserves_wake_requirement(session):
    with session(seconds=0) as s:
        say(s, "Джарвис, привет")
        assert answer(s) is None
        ignored(s)
        assert len(s.queries) == 1


@pytest.mark.parametrize("restart", ["mute", "disconnect"])
def test_old_ack_cannot_reopen_after_restart(session, restart):
    with session() as s:
        token = first(s)
        if restart == "disconnect":
            s.ws = s.reconnect()
        else:
            s.ws.send_json(dict(type="mute", mic_id="test"))
            expect(s.ws, "muted")
            s.ws.send_json(dict(type="mic", source="browser", mic_id="next"))
            expect(s.ws, "listening")
        s.ws.send_json(dict(type="played", playback_id=token))
        ignored(s)
        assert len(s.queries) == 1


def test_pause_during_generation_opens_follow_up_without_a_wake_word(session):
    with session() as s:
        s.ws.send_json(dict(type="ask", text="Задержка"))
        expect(s.ws, "turn")
        expect(s.ws, "delta")
        assert not say(s, "Подожди.")["text"]
        assert expect(s.ws, "cancelled")["follow_up_seconds"] == 10
        expect(s.ws, "meter")
        assert say(s, "А сколько осталось?")["follow_up"]
        play(s, answer(s))
        assert s.queries == ["Задержка", "А сколько осталось?"]


@pytest.mark.parametrize("query", ["Ожидание", "Уже готово"])
def test_stop_before_first_token_and_during_queued_typed_audio(session, query):
    with session(speech="test") as s:
        s.ws.send_json(dict(type="ask", text=query))
        expect(s.ws, "turn")
        token = None
        if query == "Уже готово":
            expect(s.ws, "delta")
            # Text completion can interleave with audio delivery.
            pending = {"text_done", "audio", "pcm"}
            while pending:
                frame = s.ws.receive()
                if "bytes" in frame:
                    assert frame["bytes"] == bytes(3200) and "audio" not in pending
                    pending.remove("pcm")
                else:
                    pending.remove(json.loads(frame["text"])["type"])
            token = expect(s.ws, "done")["playback_id"]
        assert not say(s, "Стоп.")["wake"]
        expect(s.ws, "interrupt")
        expect(s.ws, "cancelled")
        expect(s.ws, "meter")
        if token:
            s.ws.send_json(dict(type="played", playback_id=token))
        ignored(s)
        assert s.queries == [query]


def test_voice_navigation_closes_window(session):
    with session(display=HoloStar) as s:
        play(s, first(s))
        assert say(s, "Покажи экран")["follow_up"]
        assert expect(s.ws, "navigate")["view"] == "screen"
        expect(s.ws, "meter")
        ignored(s)
        assert s.queries == ["Джарвис, привет"]


def test_unverified_legacy_client_never_opens_window(session):
    with session(ack=False) as s:
        assert say(s, "Джарвис, привет")["wake"]
        assert answer(s) is None
        ignored(s)
        assert s.queries == ["Джарвис, привет"]
