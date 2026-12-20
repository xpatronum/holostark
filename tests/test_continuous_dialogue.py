"""Continuous dialogue capture without a microphone, model or external service."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.asr import capture
from src.holostark.transport import Microphone
from src.holostark.conversation import DialogueWindow


class Socket:
    def __init__(self):
        self.events = asyncio.Queue()

    async def send_json(self, event):
        await self.events.put(event)

    async def next(self, kind):
        event = await asyncio.wait_for(self.events.get(), 2)
        assert event["type"] == kind
        assert event["mic_id"] == "current"
        return event


def microphone(verify=True):
    profile = Mock() if verify else None
    if profile:
        profile.status.return_value = {"ready": True}
    state = SimpleNamespace(speaker_verification=verify, microphone=True, profile=profile,
                            executor=None, wake_factory=None, command=["fake-helper"])
    listener = Mock()
    listener.return_value.feed.return_value = [{"type": "meter"}]
    chat = AsyncMock()
    chat.window = DialogueWindow(15)
    chat.playback_ack = True
    chat.busy = False
    chat.interruptible_at = Mock(return_value=None)
    return Microphone(SimpleNamespace(state=state), Socket(), asyncio.Lock(), capture.packets,
                      listener, chat, "test")


def test_dialogue_continues_across_pressure_and_stale_mute():
    async def run():
        mic = microphone()
        mic.feed(b"\0\0")
        assert mic.task is None
        mic.start("browser", "current")
        assert (await mic.socket.next("listening"))["seconds"] is None
        await mic.stop("old")
        assert mic.busy.locked()
        mic.feed(b"\0\0")
        await mic.socket.next("meter")
        # No scheduling point until the burst fills the queue.
        for _ in range(mic.queue.maxsize):
            mic.feed(b"\1\0")
        mic.feed(b"\2\0")
        assert mic.queue.qsize() == 1
        await mic.socket.next("notice")
        await mic.socket.next("meter")
        assert mic.listener.call_count == 2
        mic.listener.return_value.feed.assert_called_with(b"\2\0", None, None)
        await mic.stop("current")
        assert not (await mic.socket.next("muted"))["retryable"]
        assert not mic.busy.locked()
        assert mic.listener.return_value.close.call_count == 2

    asyncio.run(run())


@pytest.mark.parametrize("verify", [True, False])
def test_server_controls_which_unmatched_commands_can_run(verify):
    async def run():
        mic = microphone(verify)
        def result(text, wake=True):
            return dict(type="result", text=text, wake=wake, matched=False, speaker_verification=False)

        mic.listener.return_value.feed.return_value = [
            result("Джарвис, привет", wake=False), result("Мимо"), result("Джорвис, ответь"),
            result("Джарвис, стоп"), {"type": "meter"},
        ]
        mic.start("browser", "current")
        await mic.socket.next("listening")
        mic.feed(b"\0\0")
        for _ in range(0 if verify else 4):
            await mic.socket.next("result")
        await mic.socket.next("meter")
        if verify:
            mic.conversation.ask.assert_not_awaited()
            mic.conversation.cancel.assert_not_awaited()
        else:
            mic.conversation.ask.assert_awaited_once_with("Джарвис, ответь", spoken=True, acknowledge=False)
            mic.conversation.cancel.assert_awaited_once()
        assert mic.busy.locked()
        await mic.stop()

    asyncio.run(run())


@pytest.mark.parametrize("dropout", [False, True])
def test_windows_shutdown_and_device_retry(monkeypatch, dropout):
    async def run():
        mic = microphone()
        stream = asyncio.StreamReader()
        opened, closed = asyncio.Event(), asyncio.Event()

        @asynccontextmanager
        async def fake_capture(command):
            opened.set()
            try:
                yield stream
            finally:
                closed.set()

        monkeypatch.setattr(capture, "capture", fake_capture)
        mic.start("windows", "current")
        await mic.socket.next("listening")
        await asyncio.wait_for(opened.wait(), 2)
        if dropout:
            stream.feed_eof()
            await mic.socket.next("notice")
        else:
            await asyncio.wait_for(mic.stop(), 2)
        assert (await mic.socket.next("muted"))["retryable"] is dropout
        assert closed.is_set() and not mic.busy.locked()
        mic.listener.return_value.close.assert_called_once()

    asyncio.run(run())


def test_mute_during_startup_releases_late_listener():
    from threading import Event

    async def run():
        mic = microphone()
        started, release = asyncio.Event(), Event()
        loop = asyncio.get_running_loop()
        engine = Mock()

        def create(*args, **kwargs):
            loop.call_soon_threadsafe(started.set)
            assert release.wait(2)
            return engine

        mic.listener = create
        mic.start("browser", "current")
        await asyncio.wait_for(started.wait(), 2)
        loop.call_soon(release.set)
        await mic.stop()
        engine.close.assert_called_once()
        assert not mic.busy.locked()

    asyncio.run(run())


def test_windows_packets_keep_capture_time_while_recognition_is_busy(monkeypatch):
    from src.holostark import transport

    async def run():
        mic = microphone(False)
        captured = asyncio.Event()
        clock = SimpleNamespace(monotonic=lambda: 10.)
        monkeypatch.setattr(transport, "time", clock)

        async def packets(receive, command):
            yield b"first"
            yield b"queued"
            captured.set()
            await receive()

        mic.packets = packets
        mic.queue = asyncio.Queue(maxsize=64)
        blocks = mic._blocks(["fake-helper"])
        try:
            assert await anext(blocks) == (10., b"first")
            await asyncio.wait_for(captured.wait(), 1)
            clock.monotonic = lambda: 15.
            assert await anext(blocks) == (10., b"queued")
        finally:
            await blocks.aclose()

    asyncio.run(run())


def test_wake_detector_must_be_registered_and_can_change_after_mute():
    from src.holostark.errors import ProviderError

    async def run():
        mic = microphone(False)
        providers = mic.app.state.providers = Mock()
        providers.describe.return_value = {"wake": {"first": "One", "second": "Two"}}
        for key in ["unknown", "", [], False]:
            with pytest.raises(ProviderError):
                mic.start("browser", "current", key)
        assert not mic.listening
        for key in ["first", "second"]:
            mic.start("browser", "current", key)
            await mic.socket.next("listening")
            factory = mic.listener.call_args.kwargs["wake_factory"]
            factory()
            providers.create.assert_called_with("wake", key)
            await mic.stop()
            await mic.socket.next("muted")

    asyncio.run(run())
