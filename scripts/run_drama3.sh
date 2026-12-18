#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export LD_LIBRARY_PATH="/usr/local/cuda/lib64:/usr/lib/wsl/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export OMP_NUM_THREADS="${OMP_NUM_THREADS:-8}"
# GGML writes thousands of graph reuse messages to stderr even in Release builds.
exec 2> >(grep --line-buffered -vE '^(CUDA Graph id [0-9]+ reused|ggml_backend_cuda_graph_compute: CUDA graph warmup complete)$' >&2)
exec .models/audio.cpp/venv/bin/python -m uvicorn src.tts.drama3:app \
    --host 127.0.0.1 --port "${DRAMA3_PORT:-8095}" --workers 1 --no-access-log
