"""Console tests must never start a connection using an operator's local settings."""

import pytest


@pytest.fixture(autouse=True)
def isolated_console_settings(monkeypatch, tmp_path_factory):
    # Keep explicit config paths (including disposable RethinkDB fixtures) usable.
    # The default config location is independent of the UI and model asset paths.
    monkeypatch.delenv("HOLOSTARK_CONFIG", raising=False)
    monkeypatch.setattr("src.holostark.config.ROOT", tmp_path_factory.getbasetemp())


@pytest.fixture
def voice_packages(monkeypatch):
    """Set the import inventory for tests that exercise optional provider selection."""
    from src.holostark import features

    def select(*names):
        packages = {module for name in names for module in features.FEATURES[name]}
        monkeypatch.setattr(features, "find_spec", lambda module: True if module in packages else None)
        monkeypatch.delenv("HOLOSTARK_DRAMA3_BASE_URL", raising=False)
        monkeypatch.delenv("HOLOSTARK_DEFAULT_ASR", raising=False)
        monkeypatch.delenv("HOLOSTARK_PLUGINS", raising=False)
        monkeypatch.delenv("HOLOSTARK_MIC", raising=False)

    return select
