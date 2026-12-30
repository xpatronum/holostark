"""Exercise the Telegram template at its HTTPS boundary. No bot credentials or live traffic."""

import json
from unittest.mock import Mock

import pytest

from src.holostark.sdk import AgentError, RunResult, load_agent
from src.holostark.sdk.catalog import create
from src.holostark.sdk.files import read_json, write_json
from src.holostark.sdk.telegram import ChannelMonitor

TOKEN = "1234:test-credential"


@pytest.fixture
def telegram(tmp_path, monkeypatch):
    agent = create(tmp_path, "news", "demo", "News", "telegram")
    connection = Mock()
    monkeypatch.setattr("src.holostark.sdk.telegram.HTTPSConnection", connection)
    return agent, connection


def enable(agent, **overrides):
    token = agent.directory / "bot.token"
    token.write_text(TOKEN)
    token.chmod(0o600)
    config = {"mode": "live", "channels": ["@News", "-101"], "keywords": ["CAFÉ"], "timeout_seconds": 2}
    write_json(agent.directory / "channels.json", config | overrides)


def respond(connection, updates, status=200):
    response = connection.return_value.getresponse.return_value
    response.status = status
    response.read.return_value = json.dumps({"ok": True, "result": updates}).encode()


def post(key, channel=-100, username="news", **fields):
    chat = {"type": "channel", "id": channel, "username": username}
    return {"update_id": key, "channel_post": {"message_id": key + 100, "chat": chat, **fields}}


def test_default_is_offline_even_with_credentials(telegram):
    spec, connection = telegram
    enable(spec, mode="sample", channels=["@DEMO_NEWS"], keywords=["release"])
    assert load_agent(spec).run() == RunResult.OK
    assert spec.history()[0]["note"] == "Telegram mode=sample posts=2 matches=1"
    connection.assert_not_called()
    assert not (spec.directory / ".telegram.json").exists()


def test_filters_before_matching_and_acknowledges_only_a_committed_batch(telegram):
    spec, connection = telegram
    enable(spec)
    updates = [
        {"update_id": 1, "message": {"text": "private"}},
        post(2, text="Café opens on Monday"),
        post(2, text="Café opens on Monday"),
        post(3, -101, username="private", caption="Visit the café on Friday"),
        post(4, -102, username="other", text="café"),
        post(5, text="unrelated"),
        {"update_id": 6, "edited_channel_post": {}},
    ]
    respond(connection, updates)
    published = []
    assert load_agent(spec, published.append).run() == RunResult.OK
    connection.assert_called_once_with("api.telegram.org", timeout=7)
    conn = connection.return_value
    verb, path, body, headers = conn.request.call_args.args
    assert verb == "POST" and path == f"/bot{TOKEN}/getUpdates"
    assert headers["Content-Type"] == "application/json"
    assert json.loads(body) == {"offset": 0, "limit": 100, "allowed_updates": ["channel_post"], "timeout": 2}
    cursor = spec.directory / ".telegram.json"
    previous = read_json(cursor)
    assert previous["offset"] == 7
    assert previous["matches"] == [{"chat_id": -100, "message_id": 102}, {"chat_id": -101, "message_id": 103}]
    assert published[-1]["note"] == "Telegram mode=live posts=3 matches=2"
    assert all(
        v not in str(published) + str(spec.history()) + str(previous)
        for v in (TOKEN, "Linux", "macOS", "private")
    )
    assert "-100" not in str(published)
    assert cursor.stat().st_mode & 0o077 == 0
    # A new worker process would read the same cursor. A repeated page produces zero work.
    assert ChannelMonitor.from_directory(spec.directory).check() == "Telegram mode=live posts=0 matches=0"
    assert json.loads(conn.request.call_args.args[2])["offset"] == 7
    assert read_json(cursor) == previous
    assert conn.close.call_count == 2


@pytest.mark.parametrize("code", [301, 401, 403, 409, 429, 500])
def test_failure_never_follows_redirects_leaks_token_or_advances_cursor(telegram, code):
    spec, connection = telegram
    enable(spec)
    cursor = spec.directory / ".telegram.json"
    respond(connection, [post(5, text="First")])
    agent = load_agent(spec)
    assert agent.run() == RunResult.OK
    previous = cursor.read_bytes()
    respond(connection, [post(7)], code)
    assert agent.run() == RunResult.FAILED
    assert cursor.read_bytes() == previous
    assert connection.call_count == 2
    assert spec.history()[0]["state"] == "blocked"
    assert TOKEN not in str(spec.history())
    if code == 409:
        assert "webhook" in spec.history()[0]["note"]


def test_bad_json_timeouts_and_malformed_updates_keep_the_cursor(telegram):
    spec, connection = telegram
    enable(spec)
    response = connection.return_value.getresponse.return_value
    response.status = 200
    monitor = ChannelMonitor.from_directory(spec.directory)
    for payload in (
        b"{}",
        b"html",
        b'{"ok":true,"result":[{}]}',
        b'{"ok":true,"result":[{"update_id":true}]}',
    ):
        response.read.return_value = payload
        with pytest.raises(AgentError):
            monitor.check()
    connection.return_value.request.side_effect = TimeoutError(TOKEN)
    with pytest.raises(AgentError) as failure:
        monitor.check()
    assert TOKEN not in str(failure.value)
    assert not (spec.directory / ".telegram.json").exists()


@pytest.mark.parametrize(
    "config",
    [
        {"channels": []},
        {"channels": ["not a channel"]},
        {"channels": [-101]},
        {"mode": "on"},
        {"keywords": [" "]},
        {"timeout_seconds": True},
        {"token": TOKEN},
        {"url": "http://example.org"},
    ],
)
def test_invalid_settings_are_local_failures(telegram, config):
    spec, connection = telegram
    enable(spec, **config)
    assert load_agent(spec).run() == RunResult.FAILED
    assert TOKEN not in str(spec.history())
    connection.assert_not_called()


def test_private_token_is_required_and_bot_switch_resets_cursor(telegram):
    spec, connection = telegram
    enable(spec)
    path = spec.directory / "bot.token"
    path.chmod(0o644)
    agent = load_agent(spec)
    assert agent.run() == RunResult.FAILED
    path.unlink()
    assert agent.run() == RunResult.FAILED
    connection.assert_not_called()
    enable(spec, keywords=[])
    respond(connection, [post(45, text="A"), post(46, text="B")])
    assert agent.run() == RunResult.OK
    assert "matches=2" in spec.history()[0]["note"]
    path.write_text("9876:second-test-bot")
    respond(connection, [])
    assert agent.run() == RunResult.OK
    assert json.loads(connection.return_value.request.call_args.args[2])["offset"] == 0
