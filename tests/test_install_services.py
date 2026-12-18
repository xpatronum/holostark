"""Exercise the user service installer without touching the host user manager."""
import os
import sys

import pytest

from src.holostark.launcher import services

pytestmark = pytest.mark.skipif(os.name == "nt", reason="systemd uses POSIX paths")


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    root = tmp_path / "Голос & Tests %h $USER @PYTHON@"
    root.mkdir()
    monkeypatch.setattr(services, "ROOT", root)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.chdir(tmp_path)
    return root


def test_units_follow_checkout_and_keep_local_overrides(checkout, tmp_path, monkeypatch):
    config = tmp_path / "custom config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    units = config / "systemd/user"
    override = units / "holostark-drama3.service.d/override.conf"
    override.parent.mkdir(parents=True)
    override.write_text("[Service]\nEnvironment=DRAMA3_REFERENCES=0001\n")
    for root in (checkout, tmp_path / "moved"):
        if root != checkout:
            checkout.rename(root)
        monkeypatch.setattr(services, "ROOT", root)
        interpreter = str(root / "venv/bin/python")
        monkeypatch.setattr(sys, "executable", interpreter)
        services.install_services(["lab", "board"])
        expected = "WorkingDirectory=" + str(root).replace("%", "%%")
        for key, name in (("lab", "holostark-drama3"), ("board", "holostar")):
            unit = (units / f"{name}.service").read_text()
            assert expected in unit.splitlines()
            assert f'Environment="HOLOSTARK_HOME={str(root).replace("%", "%%")}"' in unit.splitlines()
            escaped = interpreter.replace("%", "%%")
            assert f'ExecStart=":{escaped}" -m src.holostark run {key}' in unit.splitlines()
        assert "DRAMA3_REFERENCES=0001" in override.read_text()


def test_single_unit_uses_default_user_config(checkout, tmp_path):
    services.install_services(["board"])
    units = tmp_path / ".config/systemd/user"
    assert [entry.name for entry in units.iterdir()] == ["holostar.service"]


def test_rejects_multiline_path_before_writing(checkout, tmp_path, monkeypatch):
    monkeypatch.setattr(services, "ROOT", tmp_path / "bad\npath")
    with pytest.raises(ValueError, match="WorkingDirectory"):
        services.install_services(["board"])
    assert not (tmp_path / ".config").exists()


def test_rejects_invalid_executable(checkout, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "executable", "/bad\"path/bin/python")
    with pytest.raises(ValueError, match="interpreter path"):
        services.install_services(["board"])
    assert not (tmp_path / ".config").exists()
