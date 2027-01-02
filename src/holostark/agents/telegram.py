"""Opt-in Telegram Bot API reader. No posting, webhooks or account sessions."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from http.client import HTTPException, HTTPSConnection
from pathlib import Path

from .context import AgentError
from .files import read_json, write_json

_SAMPLE = [
    {
        "update_id": 1,
        "channel_post": {
            "chat": {"id": -101, "type": "channel", "username": "demo_news"},
            "message_id": 10,
            "text": "Python release notes",
        },
    },
    {
        "update_id": 2,
        "channel_post": {
            "chat": {"id": -101, "type": "channel", "username": "demo_news"},
            "message_id": 11,
            "caption": "Community meetup",
        },
    },
    {
        "update_id": 3,
        "channel_post": {
            "chat": {"id": -102, "type": "channel", "username": "elsewhere"},
            "message_id": 12,
            "text": "Python tips",
        },
    },
]


def _token(directory: Path) -> str:
    path = directory / "bot.token"
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise AgentError("Put a dedicated bot token in bot.token with permissions 0600.")
    with path.open("rb") as stream:
        raw = stream.read(256).strip()
    if not re.fullmatch(rb"[0-9]{1,20}:[A-Za-z0-9_-]{1,200}", raw):
        raise AgentError("Check the format of bot.token.")
    return raw.decode("ascii")


def _updates(token: str, offset: int, timeout: int) -> list:
    body = {
        "offset": offset,
        "limit": 100,
        "timeout": timeout,
        "allowed_updates": ["channel_post"],
    }
    conn = HTTPSConnection("api.telegram.org", timeout=timeout + 5)
    try:
        # Keep the credential on a fixed HTTPS origin. Never follow redirects or print the response.
        conn.request(
            "POST",
            f"/bot{token}/getUpdates",
            json.dumps(body),
            {"Content-Type": "application/json"},
        )
        response = conn.getresponse()
        if response.status == 409:
            raise AgentError("Use a dedicated bot without a webhook or another poller.")
        if response.status in (401, 404):
            raise AgentError("Telegram rejected the token. Check bot.token.")
        if response.status != 200:
            raise AgentError(f"Telegram returned HTTP {response.status}.")
        limit = 4 * 1024 * 1024
        payload = response.read(limit + 1)
        if len(payload) > limit:
            raise AgentError("Telegram response exceeds 4 MiB.")
        data = json.loads(payload)
        if (
            not isinstance(data, dict)
            or data.get("ok") is not True
            or not isinstance(data.get("result"), list)
            or len(data["result"]) > 100
        ):
            raise AgentError("Invalid Telegram response.")
        return data["result"]
    except (HTTPException, OSError, ValueError):
        raise AgentError("Telegram request failed. Check connectivity and retry.") from None
    finally:
        conn.close()


@dataclass(frozen=True)
class ChannelMonitor:
    directory: Path
    mode: str
    channels: set[str]
    keywords: tuple[str, ...]
    timeout: int

    @classmethod
    def from_directory(cls, directory: Path) -> ChannelMonitor:
        try:
            config = read_json(directory / "channels.json")
        except (ValueError, OSError):
            raise AgentError("Check channels.json.") from None
        mode = config.get("mode")
        channels = config.get("channels")
        keywords = config.get("keywords")
        timeout = config.get("timeout_seconds", 5)
        if set(config) - {
            "mode",
            "channels",
            "keywords",
            "timeout_seconds",
        } or mode not in (
            "sample",
            "live",
        ):
            raise AgentError("Use mode sample or live and the documented fields in channels.json.")
        if (
            not isinstance(channels, list)
            or not channels
            or not all(
                isinstance(s, str) and re.fullmatch(r"(@[A-Za-z0-9_]{1,32}|-[0-9]{1,20})", s) for s in channels
            )
        ):
            raise AgentError("List allowed @usernames or negative channel IDs as strings in channels.json.")
        if not isinstance(keywords, list) or not all(isinstance(k, str) and k.strip() for k in keywords):
            raise AgentError("Set keywords to a list of words or [] for all posts.")
        if type(timeout) is not int or not 1 <= timeout <= 30:
            raise AgentError("Choose timeout_seconds between 1 and 30.")
        return cls(
            directory,
            mode,
            {s.casefold() for s in channels},
            tuple(k.strip().casefold() for k in keywords),
            timeout,
        )

    def _select(self, updates: list, offset: int) -> tuple[int, list[dict], int]:
        posts = 0
        matches = []
        seen = set()
        next_offset = offset
        for update in updates:
            if not isinstance(update, dict) or type(update.get("update_id")) is not int or update["update_id"] < 0:
                raise AgentError("Invalid Telegram update. Cursor unchanged.")
            if update["update_id"] < offset or update["update_id"] in seen:
                continue
            seen.add(update["update_id"])
            next_offset = max(next_offset, update["update_id"] + 1)
            message = update.get("channel_post")
            if message is None:
                continue
            if not isinstance(message, dict) or not isinstance(message.get("chat"), dict):
                raise AgentError("Invalid Telegram post. Cursor unchanged.")
            chat = message["chat"]
            if chat.get("type") != "channel" or self.channels.isdisjoint(
                {str(chat["id"]), "@" + chat.get("username", "").casefold()}
            ):
                continue
            posts += 1
            text = (message.get("text") or message.get("caption") or "").casefold()
            if not self.keywords or any(word in text for word in self.keywords):
                matches.append(
                    {
                        "chat_id": int(chat["id"]),
                        "message_id": int(message["message_id"]),
                    }
                )
        return posts, matches, next_offset

    def check(self) -> str:
        if self.mode == "sample":
            posts, matches, _ = self._select(_SAMPLE, 0)
        else:
            posts, matches = self._poll()
        return f"Telegram mode={self.mode} posts={posts} matches={len(matches)}"

    def _poll(self) -> tuple[int, list[dict]]:
        cursor = self.directory / ".telegram.json"
        token = _token(self.directory)
        bot_id = token.split(":", 1)[0]
        offset = 0
        if cursor.exists():
            previous = read_json(cursor)
            if previous.get("bot") == bot_id:
                if (
                    type(previous.get("offset")) is not int
                    or previous["offset"] < 0
                    or type(previous.get("received")) is not int
                ):
                    raise AgentError("Check the local Telegram cursor.")
                # Telegram may choose a new random update ID after a week without updates.
                if time.time() - previous["received"] < 7 * 86400:
                    offset = previous["offset"]
        posts, matches, next_offset = self._select(_updates(token, offset, self.timeout), offset)
        if next_offset > offset:
            # Commit the references with the cursor, before the next request can acknowledge them.
            write_json(
                cursor,
                {
                    "bot": bot_id,
                    "offset": next_offset,
                    "received": int(time.time()),
                    "posts": posts,
                    "matches": matches,
                },
            )
        return posts, matches
