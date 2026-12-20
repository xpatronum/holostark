"""Stop the current voice turn while keeping the microphone available."""
import asyncio
import time
from unittest.mock import AsyncMock, Mock

import pytest

from src.harness.mask import TextDelta, TurnCompleted
from src.holostark.conversation import Conversation


@pytest.mark.parametrize("cleanup_error", [False, True])
def test_audio_stops_before_slow_harness_cleanup(cleanup_error):
    async def run():
        cleanup = asyncio.Event()
        stopped = asyncio.Event()
        voice_closed = asyncio.Event()
        pcm = asyncio.Event()

        async def answer(request):
            yield TextDelta("Готовлю ответ.")
            await asyncio.Event().wait()

        async def audio(text):
            try:
                yield b"\0\0"
                await asyncio.Event().wait()
            finally:
                voice_closed.set()
                if cleanup_error:
                    raise RuntimeError("speech stream closed")

        async def send(event):
            if event["type"] == "interrupt":
                stopped.set()

        socket = AsyncMock()
        socket.send_json.side_effect = send
        socket.send_bytes.side_effect = lambda _: pcm.set()

        async def shutdown():
            await cleanup.wait()

        harness = Mock(stream=answer, cancel=shutdown)
        voice = Mock(stream=audio, sample_rate=16000)
        chat = Conversation(socket, harness, voice, Mock(), playback_ack=True)
        await chat.ask("Вопрос")
        await asyncio.wait_for(pcm.wait(), 2)
        turn = chat.interruptible_at(time.monotonic())
        assert turn
        cancel = asyncio.create_task(chat.cancel(turn_id=turn))
        try:
            await asyncio.wait_for(stopped.wait(), 2)
            await asyncio.wait_for(voice_closed.wait(), 2)
            assert not cancel.done()
        finally:
            cleanup.set()
            await asyncio.wait_for(cancel, 2)
        assert not chat.history
        assert chat.interruptible_at(time.monotonic()) is None
        socket.send_bytes.assert_awaited_once()
        assert [call.args[0]["type"] for call in socket.send_json.await_args_list] == [
            "turn", "delta", "audio", "interrupt", "cancelled",
        ]

    asyncio.run(run())


def test_typed_reply_can_be_interrupted_until_playback_ack():
    async def run():
        async def answer(request):
            yield TextDelta("Ответ.")
            yield TurnCompleted()

        async def audio(text):
            yield b"\0\0"

        socket = AsyncMock()
        voice = Mock(stream=audio, sample_rate=16000)
        chat = Conversation(socket, Mock(stream=answer), voice, Mock(), playback_ack=True, follow_up_seconds=15)
        before = time.monotonic() - 1
        await chat.ask("Вопрос")
        await asyncio.wait_for(chat.task, 2)
        event = socket.send_json.await_args.args[0]
        assert event["type"] == "done"
        assert chat.interruptible_at(before) is None
        chat.played("wrong")
        assert chat.interruptible_at(time.monotonic()) == event["playback_id"]
        assert not chat.played(event["playback_id"])
        assert not chat.window.active
        assert chat.interruptible_at(time.monotonic()) is None

    asyncio.run(run())


def test_disconnect_never_sends_playback_commands_to_closed_socket():
    async def run():
        async def answer(request):
            yield TextDelta("Готово.")
            yield TurnCompleted()

        async def audio(text):
            yield b"\0\0"

        socket = AsyncMock()
        harness = Mock(stream=answer, close=AsyncMock())
        voice = Mock(stream=audio, sample_rate=16000)
        chat = Conversation(socket, harness, voice, Mock(), playback_ack=True)
        await chat.ask("Вопрос")
        await asyncio.wait_for(chat.task, 2)
        assert chat.busy
        socket.send_json.reset_mock()
        await chat.close()
        socket.send_json.assert_not_awaited()
        harness.close.assert_awaited_once()
        assert not chat.busy

    asyncio.run(run())
