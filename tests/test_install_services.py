"""Exercise the user service installer without touching the host user manager."""

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / "Голос & Tests %h $USER"
    for relative in (
        "scripts/install_services.py",
        "configs/tts/holostark-drama3.service.in",
        "tools/holostar/holostar.service.in",
    ):
        dest = root / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(__file__).resolve().parents[1] / relative, dest)
    return root


def install(root, *services, config=""):
    return subprocess.run(
        [sys.executable, root / "scripts/install_services.py", *services],
        cwd=root.parent,
        env={**os.environ, "HOME": str(root.parent), "XDG_CONFIG_HOME": str(config)},
        capture_output=True, text=True, check=True,
    )


def test_units_follow_checkout_and_keep_local_overrides(checkout, tmp_path):
    config = tmp_path / "custom config"
    units = config / "systemd/user"
    override = units / "holostark-drama3.service.d/override.conf"
    override.parent.mkdir(parents=True)
    override.write_text("[Service]\nEnvironment=DRAMA3_REFERENCES=0001\n")
    for root in (checkout, tmp_path / "moved"):
        if root != checkout:
            checkout.rename(root)
        install(root, "holostark-drama3", "holostar", config=config)
        expected = "WorkingDirectory=" + str(root.resolve()).replace("%", "%%")
        for name in ("holostark-drama3", "holostar"):
            unit = (units / f"{name}.service").read_text()
            assert expected in unit.splitlines()
            assert "@PROJECT_ROOT@" not in unit
        assert "ExecStart=bash scripts/run_drama3.sh" in (units / "holostark-drama3.service").read_text()
        assert "DRAMA3_REFERENCES=0001" in override.read_text()


def test_single_unit_uses_default_user_config(checkout, tmp_path):
    install(checkout, "holostar")
    units = tmp_path / ".config/systemd/user"
    assert [entry.name for entry in units.iterdir()] == ["holostar.service"]


def test_rejects_multiline_path_before_writing(checkout, tmp_path):
    root = checkout.rename(tmp_path / "bad\npath")
    with pytest.raises(subprocess.CalledProcessError, match="exit status 2"):
        install(root, "holostar")
    assert not (tmp_path / ".config").exists()
