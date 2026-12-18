"""Install HoloStark user units from this checkout without starting any services."""

import argparse
import os
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = {
    "holostark-drama3": ROOT / "configs/tts/holostark-drama3.service.in",
    "holostar": ROOT / "tools/holostar/holostar.service.in",
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("services", nargs="+", choices=TEMPLATES)
    args = parser.parse_args()

    root = str(ROOT)
    if "\n" in root or "\r" in root or root.endswith("\\") or root != root.rstrip():
        parser.error("The checkout path cannot be represented safely in WorkingDirectory")
    # WorkingDirectory accepts spaces literally and interprets % as a unit specifier.
    root = root.replace("%", "%%")
    config = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if not config.is_absolute():
        config = Path.home() / ".config"
    units = config / "systemd/user"
    units.mkdir(parents=True, exist_ok=True)

    with TemporaryDirectory(dir=units) as staging:
        for service in args.services:
            target = units / f"{service}.service"
            template = TEMPLATES[service].read_text(encoding="utf-8")
            # Replace only the unit, leaving systemctl edit overrides in .service.d intact.
            rendered = Path(staging) / target.name
            rendered.write_text(template.replace("@PROJECT_ROOT@", root), encoding="utf-8")
            rendered.replace(target)
            print(f"Installed {target}")
    print("Run systemctl --user daemon-reload to load the new units.")


if __name__ == "__main__":
    main()
