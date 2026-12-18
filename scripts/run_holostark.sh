#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
export PATH="$HOME/.local/bin:$PATH"
export CUDA_VISIBLE_DEVICES="" OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=2 MKL_NUM_THREADS=2
export PYTHONPATH="$PWD/.models/speaker-probe/ws${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONDONTWRITEBYTECODE=1
if [[ -z "${VOICE_PYTHON:-}" ]]; then
    if [[ -n "${VIRTUAL_ENV:-}" ]]; then VOICE_PYTHON="$VIRTUAL_ENV/bin/python"
    elif [[ -x "$HOME/miniconda3/bin/python3" ]]; then VOICE_PYTHON="$HOME/miniconda3/bin/python3"
    else VOICE_PYTHON=python3
    fi
fi
exec "$VOICE_PYTHON" -m uvicorn src.holostark.app:app \
    --host 127.0.0.1 --port "${LIVE_VOICE_PORT:-8097}" --no-access-log --no-proxy-headers \
    --ws auto --ws-max-size 16384 --ws-max-queue 18
