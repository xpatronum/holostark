#!/usr/bin/env bash
# Install the optional board locally. Never replace the database password or Codex hooks.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
root="$HOME/.local/share/holostar"
conf="$HOME/.config/holostar/db.conf"
mkdir -p "$root/holostar" "$HOME/.local/bin" "$HOME/.config/holostar" \
    "$HOME/.local/state/holostar/inbox"
if [[ ! -e "$conf" ]]; then
    ( set -o noclobber; python3 -c 'import secrets; print("initial-password=" + secrets.token_hex(32))' > "$conf" )
fi
if [[ ! -x "$root/venv/bin/python" ]]; then
    python3 -m venv "$root/venv"
fi
"$root/venv/bin/python" -m pip install -r tools/holostar/requirements.txt
install -m 600 tools/holostar/{agent,collector,store,hook}.py "$root/holostar/"
install -m 600 tools/holostar/hook.py "$root/hook.py"
cat > "$HOME/.local/bin/holostar" <<'CLI'
#!/bin/sh
set -eu
cd "$HOME/.local/share/holostar"
exec "$HOME/.local/share/holostar/venv/bin/python" -E -s -B -m holostar.agent "$@"
CLI
chmod 700 "$HOME/.local/bin/holostar"
docker compose -f tools/holostar/compose.yaml up -d --wait
echo 'Launch from the repository root with ~/.local/share/holostar/venv/bin/python -m tools.holostar.server'
