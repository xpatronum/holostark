"""Run the dialogue with synthetic text and speech, without opening any devices."""
import asyncio

import pytest

from src.harness.direct import DirectHarness
from src.harness.mask import IAgentHarness, TextDelta, ToolStarted, TurnCompleted, VoiceCue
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


class Lookup(IAgentHarness):
    def __init__(self, tool="web"):
        self.tool = tool
        self.release = asyncio.Event()
        self.cancelled = 0

    async def stream(self, request):
        if self.tool:
            yield ToolStarted(self.tool)
        await self.release.wait()
        yield ToolStarted("board")
        yield TextDelta("Готово.")
        yield TurnCompleted()

    async def cancel(self):
        self.cancelled += 1


class CueVoice:
    sample_rate = 16000

    def __init__(self):
        self.phrases = []
        self.playing = asyncio.Event()

    async def stream(self, text):
        self.phrases.append(text)
        yield b"ab"
        self.playing.set()


@pytest.mark.parametrize("tool,expected", [
    ("web", "Сейчас поищу."), ("board", "Проверю доску."), (None, "Секунду."),
])
def test_one_local_cue_precedes_answer_and_never_enters_history(tool, expected):
    async def check():
        out, voice, lookup = Output(), CueVoice(), Lookup(tool)
        settings = SpeechSettings(web_reply="Сейчас поищу.", board_reply="Проверю доску.",
                                  waiting_reply="Секунду.", waiting_delay=.01, queue_size=1)
        chat = Conversation(out, lookup, voice, lambda _: None, speech_settings=settings)
        await chat.ask("Проверь.")
        await asyncio.wait_for(voice.playing.wait(), 1)
        assert voice.phrases == [expected] and out.events[-2:] == ["audio", "pcm"]
        assert "delta" not in out.events and not chat.history
        lookup.release.set()
        await asyncio.wait_for(chat.task, 1)
        assert voice.phrases == [expected, "Готово."]
        assert out.events.count("pcm") == 2 and out.events[-1] == "done"
        assert [m["content"] for m in chat.history] == ["Проверь.", "Готово."]
        await chat.close()

    asyncio.run(check())


@pytest.mark.parametrize("mode", ["slow", "failed", "timeout", "instant", "disabled"])
def test_optional_cue_never_blocks_a_ready_answer(mode):
    async def check():
        out, lookup = Output(), Lookup()
        started, closed = asyncio.Event(), asyncio.Event()

        class Voice(CueVoice):
            async def stream(self, text):
                self.phrases.append(text)
                if text != "Готово.":
                    started.set()
                    try:
                        if mode == "failed":
                            raise OSError("private")
                        await asyncio.Event().wait()
                    finally:
                        closed.set()
                assert not started.is_set() or closed.is_set()
                yield b"ab"

        voice = Voice()
        settings = SpeechSettings(cue_timeout=.03 if mode == "timeout" else 5,
                                  web_reply=None if mode == "disabled" else "Поищу.")
        chat = Conversation(out, lookup, voice, lambda _: None, speech_settings=settings)
        if mode == "instant":
            lookup.release.set()
        await chat.ask("Проверь.")
        if mode == "disabled":
            await asyncio.sleep(0)
        elif mode != "instant":
            await asyncio.wait_for(started.wait(), 1)
            if mode == "timeout":
                await asyncio.wait_for(closed.wait(), 1)
        lookup.release.set()
        await asyncio.wait_for(chat.task, 1)
        assert voice.phrases == (["Готово."] if mode in ("disabled", "instant") else ["Поищу.", "Готово."])
        assert "speech_error" not in out.events and out.events.count("pcm") == 1
        assert out.events[-1] == "done"
        await chat.close()

    asyncio.run(check())


def test_interrupt_during_audible_cue_closes_both_streams():
    async def check():
        out, voice, lookup = Output(), SlowVoice(True), Lookup()
        settings = SpeechSettings(web_reply="Ищу.")
        chat = Conversation(out, lookup, voice, lambda _: None, speech_settings=settings)
        await chat.ask("Проверь.")
        await asyncio.wait_for(voice.waiting.wait(), 1)
        await asyncio.wait_for(chat.cancel(), 1)
        assert voice.closed and lookup.cancelled == 1
        assert out.events == ["turn", "activity", "audio", "pcm", "cancelled"]
        assert not chat.history
        await chat.close()

    asyncio.run(check())


class ContextualLookup(IAgentHarness):
    supports_voice_cues = True

    def __init__(self, *, cue="Пора пересчитать агентов.", tool="board", wait=False):
        self.requests = []
        self.cue = cue
        self.tool = tool
        self.wait = wait
        self.release = asyncio.Event()

    async def stream(self, request):
        self.requests.append(request)
        if self.cue is not None:
            yield VoiceCue(self.cue)
            yield VoiceCue("Повтор.")
        if self.tool:
            yield ToolStarted(self.tool)
        if self.wait:
            await self.release.wait()
        await asyncio.sleep(0)
        yield TextDelta("Готово.")
        yield TurnCompleted()


@pytest.mark.parametrize("tool", ["web", "board", "python", "agents", None])
def test_one_request_for_contextual_voice_and_answer(tool):
    async def check():
        lookup, voice = ContextualLookup(tool=tool, wait=True), CueVoice()
        settings = SpeechSettings(model_cues={"joke": 1}, cue_prompts={"joke": "Пошути."},
                                  waiting_delay=60 if tool else .01)
        chat = Conversation(Output(), lookup, voice, lambda _: None, speech_settings=settings)
        await chat.ask("Проверь доску.")
        await asyncio.wait_for(voice.playing.wait(), 1)
        assert voice.phrases == [lookup.cue] and not chat.history
        lookup.release.set()
        await asyncio.wait_for(chat.task, 1)
        assert [req.cue_prompt for req in lookup.requests] == ["Пошути."]
        assert voice.phrases == [lookup.cue, "Готово."]
        assert [m["content"] for m in chat.history] == ["Проверь доску.", "Готово."]
        await chat.ask("И ещё раз.")
        await asyncio.wait_for(chat.task, 1)
        assert lookup.cue not in str(lookup.requests[-1].messages)
        assert voice.phrases == [lookup.cue, "Готово.", "Готово."]
        await chat.reset()
        voice.playing.clear()
        lookup.release.clear()
        await chat.ask("Новая беседа.")
        await asyncio.wait_for(voice.playing.wait(), 1)
        assert voice.phrases[-1] == lookup.cue
        await chat.close()

    asyncio.run(check())


@pytest.mark.parametrize("cue", [None, "Что проверить?", "Ищу.\nТекст", "Сайт example.org", "а" * 73,
                                  "Приватное: 123", "два слова " * 5, "Данные <tool>"])
def test_ignore_invalid_or_missing_progress_without_falling_back_to_canned_speech(cue):
    async def check():
        lookup, voice = ContextualLookup(cue=cue), CueVoice()
        settings = SpeechSettings(model_cues={"detail": 1}, board_reply="Заглушка.")
        chat = Conversation(Output(), lookup, voice, lambda _: None, speech_settings=settings)
        await chat.ask("Проверь.")
        await chat.task
        assert lookup.requests[0].cue_prompt == settings.cue_prompts.detail
        assert voice.phrases == ["Готово."]
        await chat.close()

    asyncio.run(check())


@pytest.mark.parametrize("mode", ["fast", "off", "silent", "local", "unsupported"])
def test_contextual_cue_boundaries(mode):
    async def check():
        lookup, voice = ContextualLookup(tool=None if mode == "fast" else "board"), CueVoice()
        lookup.supports_voice_cues = mode != "unsupported"
        weights = {"silence": 1} if mode == "silent" else {"neutral": 1}
        settings = SpeechSettings(model_cues=None if mode == "local" else weights, board_reply="Доска.")
        chat = Conversation(Output(), lookup, None if mode == "off" else voice, lambda _: None,
                            speech_settings=settings)
        await chat.ask("Вопрос.")
        await chat.task
        assert lookup.requests[0].cue_prompt == (settings.cue_prompts.neutral if mode == "fast" else None)
        expected = ["Доска."] if mode in ("local", "unsupported") else []
        assert voice.phrases == (expected + ["Готово."] if mode != "off" else [])
        await chat.close()

    asyncio.run(check())


def test_interruption_closes_contextual_cue():
    async def check():
        lookup, voice, output = ContextualLookup(wait=True), SlowVoice(True), Output()
        settings = SpeechSettings(model_cues={"joke": 1})
        chat = Conversation(output, lookup, voice, lambda _: None, speech_settings=settings)
        await chat.ask("Проверь.")
        await asyncio.wait_for(voice.waiting.wait(), 1)
        await asyncio.wait_for(chat.cancel(), 1)
        assert voice.closed and not chat.history and output.events[-1] == "cancelled"
        await chat.close()

    asyncio.run(check())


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
