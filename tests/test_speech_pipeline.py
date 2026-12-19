"""Run the dialogue with synthetic text and speech, without opening any devices."""
import asyncio

import pytest

from src.harness.direct import DirectHarness
from src.holostark.config import SpeechSettings
from src.holostark.conversation import Conversation, Phrases


class Output:
    def __init__(self):
        self.events = []
        self.text_done = asyncio.Event()

    async def send_json(self, data):
        self.events.append(data["type"])
        if data["type"] == "text_done":
            self.text_done.set()

    async def send_bytes(self, data):
        self.events.append("pcm")


class Text:
    async def stream(self, messages):
        for _ in range(40 if messages[-1]["content"] == "long" else 1):
            yield "Test. "


class SlowVoice:
    sample_rate = 16000

    def __init__(self, first_block=False):
        self.first_block = first_block
        self.waiting = asyncio.Event()
        self.closed = False

    async def stream(self, text):
        try:
            if self.first_block:
                yield b"ab"
            self.waiting.set()
            await asyncio.Event().wait()
        finally:
            self.closed = True


def test_overflow_preserves_text():
    async def check():
        out = Output()
        chat = Conversation(out, DirectHarness(Text()), SlowVoice(), lambda _: None)
        await chat.ask("long")
        await asyncio.wait_for(chat.task, 1)
        assert out.events.count("delta") == 40
        assert out.events.count("speech_error") == 1
        assert out.events[-1] == "done"
        assert chat.history[-1]["content"] == ("Test. " * 40).strip()
        await chat.close()

    asyncio.run(check())


@pytest.mark.parametrize("first_block", [False, True])
def test_bounded_wait_for_each_audio_block(first_block):
    async def check():
        voice, out = SlowVoice(first_block), Output()
        settings = SpeechSettings(first_timeout=.05, chunk_timeout=.05)
        chat = Conversation(out, DirectHarness(Text()), voice, lambda stage: None, speech_settings=settings)
        await chat.ask("short")
        await asyncio.wait_for(chat.task, 1)
        assert out.events.index("text_done") < out.events.index("speech_error")
        assert out.events.count("pcm") == int(first_block)
        assert voice.closed and out.events[-1] == "done"
        assert len(chat.history) == 2

    asyncio.run(check())


def test_total_speech_deadline_finishes_turn_and_releases_worker():
    async def check():
        voice, out = SlowVoice(True), Output()
        settings = SpeechSettings(drain_timeout=.05, chunk_timeout=10)
        chat = Conversation(out, DirectHarness(Text()), voice, lambda _: None, speech_settings=settings)
        await chat.ask("short")
        await asyncio.wait_for(chat.task, 1)
        assert out.events.count("pcm") == 1
        assert out.events[-2:] == ["speech_error", "done"]
        assert voice.closed and chat.task.done() and len(chat.history) == 2
        await chat.close()

    asyncio.run(check())


def test_interrupt_speech_retains_complete_text_and_releases_stream():
    async def check():
        voice, out = SlowVoice(True), Output()
        chat = Conversation(out, DirectHarness(Text()), voice, lambda stage: None)
        await chat.ask("short")
        await asyncio.wait_for(voice.waiting.wait(), 1)
        await asyncio.wait_for(out.text_done.wait(), 1)
        await asyncio.wait_for(chat.cancel(), 1)
        assert voice.closed and out.events[-1] == "cancelled"
        assert "speech_error" not in out.events and "done" not in out.events
        assert len(chat.history) == 2
        await chat.reset()
        assert not chat.history

    asyncio.run(check())


def test_decimal_point_across_deltas():
    p = Phrases()
    assert not list(p.push("Версия 3."))
    assert list(p.push("14 вышла.")) == ["Версия 3.14 вышла."]
    assert list(p.push("Итог 4.", final=True)) == ["Итог 4."]
