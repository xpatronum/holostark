"""Console tests must never start a connection using an operator's local settings."""

import pytest


@pytest.fixture(autouse=True)
def isolated_console_settings(monkeypatch, tmp_path_factory):
    # Keep explicit config paths (including disposable RethinkDB fixtures) usable.
    # The default config location is independent of the UI and model asset paths.
    monkeypatch.delenv("HOLOSTARK_CONFIG", raising=False)
    monkeypatch.setattr("src.holostark.config.ROOT", tmp_path_factory.getbasetemp())
