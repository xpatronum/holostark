"""The Live Status roadmap is scoped to a single configured project."""

import json
import os
from pathlib import Path

import pytest

from src.holostark import live_project
from src.holostark.live_project import LiveProject

EMPTY = {"roadmap": None}
pytestmark = pytest.mark.skipif(
    os.name != "posix", reason="descriptor-relative reads require POSIX"
)


def _write(path: Path, content: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def test_roadmap_projects_only_public_fields_and_valid_states(tmp_path):
    raw = {
        "goal": " Демо\u202e\n за    30 минут ",
        "secret": "not for display",
        "phases": [
            {"name": "One", "state": "done"},
            {"name": "Two", "state": "review"},
            {
                "name": "Three",
                "state": "running",
                "hours": [4, 6.5],
                "steps": [
                    {"name": "Terrain", "done": True},
                    {"name": "Castle", "done": 1},
                    None,
                ],
            },
            {"name": "Four", "state": ["blocked"], "steps": "invalid"},
            {"name": None},
            "bad phase",
        ],
    }
    _write(tmp_path / "docs/roadmap.json", json.dumps(raw).encode())
    assert LiveProject(tmp_path).snapshot()["roadmap"] == {
        "incomplete": True,
        "goal": "Демо за 30 минут",
        "phases": [
            {"name": "One", "state": "done", "steps": []},
            {"name": "Two", "state": "review", "steps": []},
            {
                "name": "Three",
                "state": "running",
                "hours": [4.0, 6.5],
                "steps": [
                    {"name": "Terrain", "done": True},
                    {"name": "Castle", "done": False},
                ],
            },
            {"name": "Four", "state": "open", "steps": []},
        ],
    }


def test_roadmap_limits(tmp_path):
    bad_hours = [
        [True, 1],
        [-1, 2],
        [4, 3],
        [0, float("inf")],
        [0, 10**400],
        [0, "1"],
        [0],
        {},
    ]
    raw = {
        "goal": "a" * 130,
        "phases": [
            {"name": "b" * 100, "steps": [{"name": "c" * 100}] * 21},
            *[{"name": "p", "hours": item} for item in bad_hours],
            *[{"name": "p"}] * 40,
        ],
    }
    _write(tmp_path / "docs/roadmap.json", json.dumps(raw).encode())
    result = LiveProject(tmp_path).snapshot()["roadmap"]
    assert result["incomplete"]
    assert result["goal"] == "a" * 120 and len(result["phases"]) == 40
    assert result["phases"][0]["name"] == "b" * 80
    assert result["phases"][0]["steps"] == [{"name": "c" * 90, "done": False}] * 20
    assert all("hours" not in p for p in result["phases"])


def test_missing_steps_or_phases_do_not_count_as_completed(tmp_path):
    complete = {"state": "done", "name": "First"}
    for phases in (
        [complete] * 40 + [{"name": "Unfinished"}],
        [dict(complete, steps=[{"name": "Next"}] * 21)],
    ):
        _write(tmp_path / "docs/roadmap.json", json.dumps({"phases": phases}).encode())
        assert LiveProject(tmp_path).snapshot()["roadmap"]["incomplete"]


def test_missing_or_damaged_plan(tmp_path):
    assert LiveProject(tmp_path).snapshot() == EMPTY
    for data in (
        b"",
        b"invalid",
        b"\xff",
        b"[]",
        b'{"phases":[]}',
        b"[" * 1500,
        b" " * (128 * 1024) + b'{"phases":[{"name":"too big"}]}',
    ):
        _write(tmp_path / "docs/roadmap.json", data)
        assert LiveProject(tmp_path).snapshot() == EMPTY


def test_rejects_links_and_special_files(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    external = tmp_path / "private"
    plan = _write(external / "docs/roadmap.json", b'{"phases":[{"name":"one"}]}')
    (tmp_path / "link").symlink_to(external)
    assert LiveProject(tmp_path / "link").snapshot() == EMPTY
    (root / "docs").symlink_to(plan.parent)
    assert LiveProject(root).snapshot() == EMPTY
    (root / "docs").unlink()
    (root / "docs").mkdir()
    file = root / "docs/roadmap.json"
    file.symlink_to(plan)
    assert LiveProject(root).snapshot() == EMPTY
    file.unlink()
    file.hardlink_to(plan)
    assert LiveProject(root).snapshot() == EMPTY
    file.unlink()
    os.mkfifo(file)
    assert LiveProject(root).snapshot() == EMPTY


def test_roadmap_never_scans_directories(tmp_path, monkeypatch):
    _write(tmp_path / "docs/roadmap.json", b'{"phases":[{"name":"one"}]}')
    with monkeypatch.context() as patch:
        patch.setattr(
            os, "scandir", lambda *_: pytest.fail("unexpected directory scan")
        )
        result = LiveProject(tmp_path).snapshot()
    assert set(result) == {"roadmap"}
    assert result["roadmap"]["phases"][0]["name"] == "one"


def test_cache_is_bounded_and_isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(live_project, "monotonic", lambda: 10)
    path = _write(tmp_path / "docs/roadmap.json", b'{"phases":[{"name":"one"}]}')
    project = LiveProject(tmp_path)
    project.snapshot()["roadmap"]["phases"].clear()
    path.unlink()
    assert project.snapshot() == {
        "roadmap": {
            "goal": "",
            "phases": [{"name": "one", "state": "open", "steps": []}],
        },
    }
    monkeypatch.setattr(live_project, "monotonic", lambda: 16)
    assert project.snapshot()["roadmap"] is None


def test_rejects_broad_roots_and_unsupported_platform(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for root in (
        tmp_path,
        tmp_path.parent,
        Path("/"),
        Path("/mnt/c"),
        Path("/mnt/c/Users/bob"),
        Path("/home/bob"),
        Path("relative"),
        tmp_path / "other/..",
    ):
        assert not live_project._allowed(root)
    assert LiveProject(tmp_path).snapshot() == EMPTY
    _write(tmp_path / "project/docs/roadmap.json", b'{"phases":[{"name":"one"}]}')
    monkeypatch.setattr(os, "supports_dir_fd", set())
    assert LiveProject(tmp_path / "project").snapshot() == EMPTY
