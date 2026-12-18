#!/usr/bin/env bash
# Install only into the current Windows user's HoloStark folder.
set -euo pipefail
cd "$(dirname "$0")/.."
target="$(py.exe -3 -I -X utf8 -c 'import os, sys
print(os.path.join(os.environ["LOCALAPPDATA"], "HoloStark", "voice", sys.implementation.cache_tag))' | tr -d '\r')"
packages=('PyAudioWPatch==0.2.12.9' 'numpy==2.5.5' 'soxr==1.2.0')
if ! py.exe -3 -I -c 'import importlib.metadata as md, sys
found = {f"{pkg.name}=={pkg.version}".lower() for pkg in md.distributions(path=[sys.argv[1]])}
sys.exit(not all(p.lower() in found for p in sys.argv[2:]))' "$target" "${packages[@]}"; then
    py.exe -3 -I -m pip install --disable-pip-version-check --only-binary=:all: \
        --target "$target" --upgrade "${packages[@]}"
fi
py.exe -3 -I -B -u "$(wslpath -w "$PWD/scripts/voice_windows_capture.py")" --list
