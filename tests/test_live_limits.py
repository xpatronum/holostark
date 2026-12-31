"""Synthetic configured rollouts only. No account, CLI or network access."""

import json
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

import pytest

from src.holostark import live_limits as limits

NOW = 1_800_000_000
EMPTY = {"source": None, "observed_ms": None, "windows": [], "stale": True}


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(limits, "time_ns", lambda: NOW * 10**9)


def rollout(folder: Path) -> Path:
    path = folder / ".codex/sessions/2027/01/15/rollout-test.jsonl"
    path.parent.mkdir(parents=True)
    return path


def config(folder, *paths, start=0):
    file = folder / "activity.toml"
    file.write_text(
        "".join(
            f"[[sources]]\npath = {json.dumps(str(p))}\nstart = {start}\n"
            for p in paths
        )
    )
    return file


def window(minutes=10080, used=12.5, reset=NOW + 3600):
    return {"window_minutes": minutes, "used_percent": used, "resets_at": reset}


def event(primary, secondary=None, *, observed=NOW, limit_id="codex"):
    return (
        json.dumps(
            {
                "timestamp": datetime.fromtimestamp(observed, UTC).isoformat(),
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {"private": "do not export"},
                    "rate_limits": {
                        "limit_id": limit_id,
                        "primary": primary,
                        "secondary": secondary,
                        "credits": {"private": "do not export"},
                    },
                },
            }
        ).encode()
        + b"\n"
    )


def test_weekly_primary_only_and_no_other_fields(tmp_path):
    path = rollout(tmp_path)
    path.write_bytes(event(window()))
    assert limits.LiveLimits(config(tmp_path, path)).snapshot() == {
        "source": limits._source(path),
        "observed_ms": NOW * 1000,
        "stale": False,
        "windows": [
            {
                "minutes": 10080,
                "used_percent": 12.5,
                "resets_ms": (NOW + 3600) * 1000,
                "expired": False,
            }
        ],
    }


def test_newest_observation_wins_without_combining_windows(tmp_path, monkeypatch):
    wsl, windows = rollout(tmp_path / "linux"), rollout(tmp_path / "win")
    wsl.write_bytes(event(window(300), window(), observed=NOW - 30))
    windows.write_bytes(
        event(window(10080, 0)) + event(window(300, 100), observed=NOW - 1)
    )
    monkeypatch.setattr(
        limits, "_source", lambda path: "windows" if path == windows else "wsl"
    )
    result = limits.LiveLimits(config(tmp_path, windows, wsl)).snapshot()
    assert result["source"] == "windows"
    assert result["windows"] == [
        {
            "minutes": 10080,
            "used_percent": 0.0,
            "resets_ms": (NOW + 3600) * 1000,
            "expired": False,
        },
    ]


def test_invalid_early_reset_cannot_displace_a_valid_reading(tmp_path):
    path = rollout(tmp_path)
    path.write_bytes(
        event(window(300, reset=NOW + 1800), observed=NOW - 60)
        + event(window(300, reset=1))
    )
    result = limits.LiveLimits(config(tmp_path, path)).snapshot()
    assert result["observed_ms"] == (NOW - 60) * 1000
    assert result["windows"][0]["resets_ms"] == (NOW + 1800) * 1000
    assert not result["stale"] and not result["windows"][0]["expired"]


@pytest.mark.parametrize("reset", [NOW - 120, NOW - 301])
def test_reset_is_validated_at_observation_but_expires_at_read_time(tmp_path, reset):
    path = rollout(tmp_path)
    path.write_bytes(event(window(300, reset=reset), observed=NOW - 300))
    result = limits.LiveLimits(config(tmp_path, path)).snapshot()
    assert result["observed_ms"] == (NOW - 300) * 1000
    assert result["stale"] and result["windows"][0]["expired"]


def test_cache_retains_only_snapshot_and_updates_expiration(tmp_path, monkeypatch):
    tick = 0
    monkeypatch.setattr(limits, "monotonic", lambda: tick)
    path = rollout(tmp_path)
    path.write_bytes(event(window(reset=NOW + 4), window(300, 100, reset=NOW + 1)))
    reader = limits.LiveLimits(config(tmp_path, path))
    initial = reader.snapshot()
    assert [w["minutes"] for w in initial["windows"]] == [300, 10080]
    initial["windows"].clear()
    path.unlink()
    monkeypatch.setattr(limits, "time_ns", lambda: (NOW + 1) * 10**9)
    cached = reader.snapshot()
    assert [w["expired"] for w in cached["windows"]] == [True, False]
    assert not cached["stale"]
    monkeypatch.setattr(limits, "time_ns", lambda: (NOW + 4) * 10**9)
    assert reader.snapshot()["stale"]
    tick = 15
    assert reader.snapshot() == EMPTY


def test_missing_or_unselected_rollout_is_never_discovered(tmp_path):
    path = rollout(tmp_path)
    path.write_bytes(event(window()))
    file = tmp_path / "activity.toml"
    reader = limits.LiveLimits(file, cache_seconds=0)
    assert reader.snapshot() == EMPTY
    for invalid in (
        "[",
        'sources = "broken"',
        "sources = [1]",
        " " * (limits._MAX_CONFIG + 1),
    ):
        file.write_text(invalid)
        assert reader.snapshot() == EMPTY
    other = tmp_path / path.name
    other.write_bytes(path.read_bytes())
    config(tmp_path, other, tmp_path / "missing")
    assert reader.snapshot() == EMPTY
    config(tmp_path, path)
    assert not reader.snapshot()["stale"]


def test_symlink_cannot_substitute_an_unselected_rollout(tmp_path):
    path = rollout(tmp_path)
    path.write_bytes(event(window()))
    symlink = path.with_name("rollout-symlink.jsonl")
    try:
        symlink.symlink_to(path)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation unavailable")
    assert limits.LiveLimits(config(tmp_path, symlink)).snapshot() == EMPTY


def test_tail_byte_budget_source_offset_and_unfinished_record(tmp_path, monkeypatch):
    path = rollout(tmp_path)
    first, second = event(window()), event(window(300))
    path.write_bytes(first + second[:-1])
    reader = limits.LiveLimits(
        config(tmp_path, path, start=len(first)), cache_seconds=0
    )
    assert reader.snapshot() == EMPTY
    path.write_bytes(first + second)
    assert reader.snapshot()["windows"][0]["minutes"] == 300
    config(tmp_path, path)
    monkeypatch.setattr(limits, "_MAX_TAIL", len(second) + 1)
    path.write_bytes(first + b"x" * (len(second) + 1) + b"\n")
    assert reader.snapshot() == EMPTY
    path.write_bytes(first + second)
    assert reader.snapshot()["windows"][0]["minutes"] == 300


def test_old_valid_record_survives_malformed_and_unrelated_events(tmp_path):
    path = rollout(tmp_path)
    old = NOW - 900
    path.write_bytes(
        event(window(), observed=old)
        + event(window(), limit_id="other")
        + event(window(), observed=NOW + 3600)
        + event(window()).replace(b'"event_msg"', b'"other"')
        + b'{"event_msg":"rate_limits","token_count":broken}\n'
        + event(None)
        + event(window(60))
        + event(window(300, True), window(10080, float("nan")))
        + event(window(300, -1), window(10080, 101))
        + event(window(reset=None), window(reset=NOW * 1000))
        + event(window(reset=False), window(300, reset=NOW + 86_400))
    )
    result = limits.LiveLimits(config(tmp_path, path)).snapshot()
    assert result["observed_ms"] == old * 1000
    assert result["stale"] and not result["windows"][0]["expired"]


@pytest.mark.parametrize(
    ("system", "release", "home", "mounted"),
    [
        ("Windows", "11", "windows", "windows"),
        ("Linux", "6.6.1-microsoft-standard-WSL2", "wsl", "windows"),
        ("Linux", "4.4.0-Microsoft", "wsl", "windows"),
        ("Linux", "6.6.1-generic", "local", "local"),
        ("Darwin", "24.0", "local", "local"),
    ],
)
def test_source_platform(monkeypatch, system, release, home, mounted):
    monkeypatch.setattr(limits.platform, "system", lambda: system)
    monkeypatch.setattr(limits.platform, "release", lambda: release)
    assert limits._source(Path("/mnt/c/Users/test/.codex/sessions")) == mounted
    assert limits._source(Path("/home/test/.codex/sessions")) == home
    assert limits._source(Path("/mnt/data/.codex/sessions")) == home


def test_short_windows_reads_include_the_latest_record_without_following_appends():
    class MountedFile(BytesIO):
        def read(self, size=-1):
            return super().read(min(65512, size))

    older = event(window(used=10), observed=NOW - 1800)
    newest = event(window(used=42))
    data = older + b"x" * (limits._MAX_TAIL - len(older + newest) - 1) + b"\n" + newest
    stream = MountedFile(data + event(window(used=75)))
    assert limits._read_slice(stream, len(data)) == data
    assert stream.tell() == limits._MAX_TAIL
    assert limits._read_slice(MountedFile(data[:-1]), len(data)) == b""


def test_shared_cache_and_refresh_budget(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    path = rollout(tmp_path)
    path.write_bytes(event(window()))
    paths = [rollout(tmp_path / str(i)) for i in range(limits._MAX_SOURCES)]
    for other in paths:
        other.touch()
    config(tmp_path, path, path, *paths)
    calls = []
    original = limits._read

    def counted(file, **kwargs):
        calls.append(file)
        return original(file, **kwargs)

    monkeypatch.setattr(limits, "_read", counted)
    reader = limits.LiveLimits(tmp_path / "activity.toml")
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: reader.snapshot(), range(8)))
    assert all(result["windows"] for result in results)
    assert calls.count(tmp_path / "activity.toml") == 1
    assert calls.count(path) == 1
    assert len(calls) == 1 + limits._MAX_SOURCES
