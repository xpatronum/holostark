#!/usr/bin/env bash
# Build the CPU streaming C API separately from the Drama 3 server.
set -euo pipefail
cd "$(dirname "$0")/.."
dest=.models/speaker-probe/live
src=${AUDIOCPP_SRC:-.models/audio.cpp/src}
if [[ -z "${AUDIOCPP_SRC:-}" && -f "$dest/CMakeCache.txt" ]]; then
    cached=$(sed -n 's/^CMAKE_HOME_DIRECTORY:INTERNAL=//p' "$dest/CMakeCache.txt")
    if [[ -f "$cached/CMakeLists.txt" ]]; then src=$cached; fi
fi
if [[ ! -f "$src/CMakeLists.txt" ]]; then
    echo 'Run scripts/setup_drama3.sh or set AUDIOCPP_SRC to the audio.cpp source tree.' >&2
    exit 1
fi
cmake -S "$src" -B "$dest" \
    -DCMAKE_BUILD_TYPE=Release -DAUDIOCPP_BUILD_C_API=ON \
    -DAUDIOCPP_MODEL_SET=custom -DAUDIOCPP_MODELS=gigaam_asr \
    -DENGINE_ENABLE_CUDA=OFF -DENGINE_ENABLE_VULKAN=OFF \
    -DAUDIOCPP_BUILD_NATIVE_MODEL_MANAGER=OFF \
    -DENGINE_ENABLE_NATIVE_CPU=ON -DENGINE_ENABLE_CPU_ALL_VARIANTS=OFF
cmake --build "$dest" --target audiocpp -j5
