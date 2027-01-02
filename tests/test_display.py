"""Exercise the native screen through the same authenticated socket as speech."""
import asyncio
from contextlib import contextmanager
import json
import re

from fastapi.testclient import TestClient
import pytest

from holostark.harness.mask import IAgentHarness, ScreenCard, ScreenReport, SubagentStarted, TextDelta, TurnCompleted
from holostark import app as console
from holostark.display import HoloStar
from holostark.events import VoiceEvents
from holostark.registry import Registry
from holostark.tts.mask import ISpeechProvider

BASE = "http://127.0.0.1:8097"


class Assistant(IAgentHarness):
    def __init__(self):
        self.requests = []

    async def stream(self, request):
        self.requests.append(request.messages)
        command = request.messages[-1]["content"]
        if command == "card":
            yield ScreenCard("Roadmap", "<b>Only on screen</b>")
        if command == "report":
            yield ScreenReport({"tasks": {"done": 37}})
        if command == "delegate":
            yield SubagentStarted()
            yield SubagentStarted()
            await asyncio.sleep(60)
        yield TextDelta("Готово.")
        yield TurnCompleted()


class Speech(ISpeechProvider):
    sample_rate = 24000

    def __init__(self):
        self.phrases = []

    async def stream(self, text):
        self.phrases.append(text)
        yield bytes(2)


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    # Local workspace shortcuts must not change the default display in this fixture.
    config = tmp_path / "display.yaml"
    config.write_text("{}")
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(config))
    monkeypatch.setenv("HOLOSTARK_MIC", "off")
    registry, agent, speech = Registry(), Assistant(), Speech()
    registry.add("harness", "test", "Test", lambda: agent)
    registry.add("speech", "test", "Test", lambda: speech)
    return registry, agent, speech


@contextmanager
def connected(runtime, **kwargs):
    app = console.create_app(providers=runtime[0], native=False, **kwargs)
    with TestClient(app, base_url=BASE) as client:
        token = re.search('name="voice-token" content="([^"]+)', client.get("/").text)[1]
        with client.websocket_connect("ws://127.0.0.1:8097/dialogue", headers={"origin": BASE}) as ws:
            ws.send_json({"token": token})
            assert ws.receive_json()["type"] == "ready"
            yield client, ws, app


def ask(ws, text):
    ws.send_json({"type": "ask", "text": text})


def answer(ws, query):
    ask(ws, query)
    events = []
    for _ in range(16):
        message = ws.receive()
        if "bytes" in message:
            continue
        event = json.loads(message["text"])
        assert event["type"] not in ("error", "speech_error")
        events.append(event)
        if event["type"] == "done":
            return events
    pytest.fail("Turn did not finish")


@pytest.mark.parametrize("start, active", [(False, "voice"), (True, "board")])
def test_console_and_voice_profile_share_navigation_and_theme(runtime, start, active):
    with connected(runtime, start_on_display=start) as (client, _, _):
        headers = []
        for path, current in [("/", active), ("/profile", "profile")]:
            page = client.get(path).text
            assert 'href="/assets/theme.css"' in page
            assert "APP_HEADER" not in page and "INITIAL_VIEW" not in page
            header = re.search(r'<header class="app-header">.*?</header>', page, re.S)[0]
            assert 'aria-label="HoloStark"' in header
            assert ('id="prismDetail"' in page) == (path == "/")
            assert ('src="/assets/prism.svg"' in page) == (path == "/")
            assert header.count('aria-current="page"') == 1
            assert f'id="{current}Nav" aria-current="page"' in header
            assert all(f'href="{url}"' in header for url in ("/#voice", "/#board", "/profile"))
            for language in ("en", "ru"):
                assert header.count(f'data-language="{language}"') == 1
            headers.append(header.replace(' aria-current="page"', ''))
            for name in ("clock", "linkState", "linkDot"):
                assert page.count(f'id="{name}"') == 1
        assert headers[0] == headers[1]
        assert 'id="timer"' in page and 'id="wave"' in page
        assert client.get("/assets/theme.css").status_code == 200
        for name in ("mark", "prism"):
            asset = client.get(f"/assets/{name}.svg")
            assert asset.status_code == 200
            assert asset.headers["content-type"].startswith("image/svg+xml")
            assert "<svg" in asset.text and "<script" not in asset.text


def test_screen_belongs_to_the_console(runtime):
    with connected(runtime, start_on_display=True) as (client, _, _):
        page = client.get("/")
        assert '<body data-view="board">' in page.text
        assert 'id="display"' in page.text and "<iframe" not in page.text
        assert 'id="projectsNav"' not in page.text
        workspace = page.text.split('id="workspaceView"', 1)[1].split("</section>", 1)[0]
        assert 'id="holostar"' in workspace
        for control in ("analyticsView", "projectsView", "splitView"):
            assert f'id="{control}"' not in page.text
        for control in ("insights", "screenCompose", "screenMic"):
            assert f'id="{control}"' in page.text
            assert f'id="{control}"' not in workspace
        assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
        assert client.get("/board/", follow_redirects=False).headers["location"] == "/#board"
        assert client.get("/board/api/board").status_code == 404
        assert client.get("/assets/display.py").status_code == 404
        for asset in ("display.js", "display.css", "console.js", "answer.js", "i18n.js", "system-messages.js"):
            response = client.get("/assets/" + asset)
            assert response.status_code == 200 and "/board/api/" not in response.text


@pytest.mark.parametrize("query, present", [
    ("Джарвис, выведи на экран план", True),
    ("Покажи, пожалуйста, список на экране.", True),
    ("Jarvis, please show a summary on screen", True),
    ("Не выводи на экран", False),
    ("Как перевести «покажи на экране»?", False),
    ("Придумай название для экрана", False),
])
def test_one_turn_for_the_screen(runtime, query, present):
    with connected(runtime) as (_, ws, _):
        events = answer(ws, query)
        assert events[0] == {"type": "turn", "text": query}
        assert [e for e in events if e["type"] == "display"] == (
            [{"type": "display", "view": "answer"}] if present else []
        )
        if present:
            assert events[1]["type"] == "display"
        assert [e["text"] for e in events if e["type"] == "delta"] == ["Готово."]
        assert len(runtime[1].requests) == 1
        assert runtime[2].phrases == ["Готово."]


def test_navigation_preserves_an_active_turn(runtime):
    with connected(runtime) as (_, ws, _):
        ask(ws, "delegate")
        assert ws.receive_json()["type"] == "turn"
        for _ in range(2):
            assert ws.receive_json() == {"type": "activity", "stage": "subagent_started"}
        for query, target in [("Покажи агентов", "agents"), ("Закрой экран", "voice"),
                              ("Открой экран", "screen"), ("Покажи последний ответ", "last")]:
            ask(ws, query)
            assert ws.receive_json() == {"type": "navigate", "view": target}
        ws.send_json({"type": "cancel"})
        assert ws.receive_json()["type"] == "cancelled"
        assert len(runtime[1].requests) == 1


def test_display_card_stays_out_of_speech_and_history(runtime):
    with connected(runtime) as (_, ws, _):
        events = answer(ws, "card")
        assert events[1] == {"type": "display", "view": "card", "title": "Roadmap",
                             "text": "<b>Only on screen</b>"}
        assert "Only on screen" not in str(events[2:])
        assert runtime[2].phrases == ["Готово."]
        answer(ws, "next")
        assert "Only on screen" not in str(runtime[1].requests)


def test_chart_data_only_reaches_the_local_screen(runtime):
    with connected(runtime) as (_, ws, _):
        events = answer(ws, "report")
        assert events[1] == {"type": "display", "view": "report", "report": {"tasks": {"done": 37}}}
        assert runtime[2].phrases == ["Готово."]
        answer(ws, "next")
        assert "37" not in str(runtime[1].requests)


def test_display_can_be_disabled_or_replaced(runtime):
    with connected(runtime, display_factory=None) as (client, ws, _):
        assert 'data-view="off"' in client.get("/").text
        assert client.get("/api/status").json()["shortcuts"] == {}
        for query in ("card", "Покажи на экране план"):
            assert all(e["type"] != "display" for e in answer(ws, query))

    class CustomScreen(HoloStar):
        shortcuts = {"карта": "screen"}

    with connected(runtime, display_factory=CustomScreen) as (client, ws, _):
        assert client.get("/api/status").json()["shortcuts"] == CustomScreen.shortcuts
        ask(ws, "Карта")
        assert ws.receive_json() == {"type": "navigate", "view": "screen"}


def test_voice_requires_a_verified_wake_request(runtime, monkeypatch):
    class Input:
        def __init__(self, profile, mode, native, recognizer, *, wake_factory=None, wake_name, minimum_db, stopped):
            assert mode == "dialogue" and not native and wake_factory is None

        def feed(self, data, follow_up=False):
            return [dict(type="result", matched=data[0] != 1, wake=data[0] != 2,
                         text="Джарвис, выведи план на экран")]

        def close(self):
            pass

    class Profile:
        def status(self):
            return {"ready": True}

    monkeypatch.setattr("holostark.asr.live_signal.Listener", Input)
    monkeypatch.delenv("HOLOSTARK_MIC")
    runtime[0].add("asr", "stub", "Test", lambda: pytest.fail("Unexpected ASR startup"))
    config = console.ConsoleConfig(voice={"wake_name": "Джарвис"})
    with connected(runtime, console_config=config, profile_factory=lambda _: Profile()) as (_, ws, app):
        ws.send_json({"type": "mic", "source": "browser"})
        assert ws.receive_json()["type"] == "listening"
        for value in (1, 2, 3):
            ws.send_bytes(bytes([value, 0]))
        for _ in range(4):
            event = ws.receive_json()
            if event["type"] == "turn":
                break
            assert event["type"] == "result"
        assert ws.receive_json() == {"type": "display", "view": "answer"}
        assert ws.receive_json()["type"] == "delta"
        assert len(runtime[1].requests) == 1


@pytest.mark.parametrize("title, text", [("x" * 121, "ok"), ("ok", "x" * 8001), (" ", "ok"), ("ok", {})])
def test_rejects_invalid_cards(title, text):
    with pytest.raises(ValueError):
        ScreenCard(title, text)


def test_event_export_is_explicit_and_contains_no_text(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("HOLOSTAR_INBOX", raising=False)
    inbox = tmp_path / ".local/state/holostar/inbox"
    inbox.mkdir(parents=True)
    VoiceEvents()("done")
    assert not list(inbox.iterdir())
    monkeypatch.setenv("HOLOSTAR_INBOX", str(inbox))
    events = VoiceEvents()
    events("private query")
    events("subagent_started")
    item, = inbox.iterdir()
    record = json.loads(item.read_text())
    assert set(record) == {"id", "at", "source", "event", "thread"}
    assert record["event"] == "subagent_started"
