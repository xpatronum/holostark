#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

runtime=.models/audio.cpp
src=$runtime/src
build=$runtime/build
venv=$runtime/venv
commit=7c0253d24a754f77484c2930a1b84e2e1435d3e8
weights=.models/Jmica--Drama-3-GGUF
gguf=drama-3-backbone-8bit-experts-Q4_K_S.gguf
revision=060acc8e5d9e5d16baf647c775dfe1a1438f5f35
sha=4ffc1028e0133497a551c5661a6b709639c4ac0da38b8d421ee51f52ab4b0574

mkdir -p "$runtime" "$weights"
if [[ ! -d "$src/.git" ]]; then
    git clone --no-checkout --depth 1 https://github.com/0xShug0/audio.cpp.git "$src"
    git -C "$src" fetch --depth 1 origin "$commit"
    git -C "$src" checkout --detach "$commit"
fi
if [[ "$(git -C "$src" rev-parse HEAD)" != "$commit" ]]; then
    echo "Expected audio.cpp $commit. Existing checkout in $src left unchanged." >&2
    exit 1
fi
git -C "$src" submodule update --init --recursive --depth 1
export PATH="/usr/local/cuda/bin:$PATH"
cmake -S "$src" -B "$build" -DCMAKE_BUILD_TYPE=Release \
    -DAUDIOCPP_DEPLOYMENT_BUILD=ON -DENGINE_ENABLE_CUDA=ON \
    -DCMAKE_CUDA_ARCHITECTURES="${DRAMA3_CUDA_ARCH:-120}" \
    -DAUDIOCPP_MODEL_SET=custom -DAUDIOCPP_MODELS=fish_drama3 \
    -DAUDIOCPP_BUILD_NATIVE_MODEL_MANAGER=OFF -DAUDIOCPP_BUILD_C_API=ON \
    -DGGML_CUDA_FA_ALL_QUANTS=OFF
cmake --build "$build" --parallel "${DRAMA3_BUILD_JOBS:-8}" --target audiocpp_cli audiocpp_server

if [[ ! -x "$venv/bin/python" ]]; then
    "${DRAMA3_PYTHON:-/usr/bin/python3}" -m venv --without-pip "$venv"
fi
python3 -m pip --python "$venv/bin/python" install -r requirements.drama3.txt
if [[ ! -f "$weights/$gguf" ]]; then
    HF_HUB_DISABLE_XET=1 HF_HUB_DOWNLOAD_TIMEOUT=90 "$venv/bin/hf" download \
        Jmica/Drama-3-GGUF "$gguf" --revision "$revision" --local-dir "$weights"
fi
printf '%s  %s\n' "$sha" "$weights/$gguf" | sha256sum --check
