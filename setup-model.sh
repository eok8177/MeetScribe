#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
command -v cmake >/dev/null || { echo 'Потрібен CMake (версія 3.10 або новіша).' >&2; exit 1; }
command -v git >/dev/null || { echo 'Потрібен git.' >&2; exit 1; }
if [[ ! -d whisper.cpp ]]; then
  git clone --depth 1 --branch v1.7.6 https://github.com/ggml-org/whisper.cpp.git whisper.cpp
fi
download_model() {
  local model="$1" minimum="$2" target="whisper.cpp/models/ggml-$1.bin" size temp
  size=$(wc -c < "$target" 2>/dev/null || echo 0)
  if (( size >= minimum )); then return; fi
  temp=$(mktemp -d "$PWD/whisper.cpp/models/.download-XXXXXX")
  if ! bash whisper.cpp/models/download-ggml-model.sh "$model" "$temp"; then
    rm -rf -- "$temp"
    return 1
  fi
  size=$(wc -c < "$temp/ggml-$model.bin")
  if (( size < minimum )); then
    rm -rf -- "$temp"
    echo 'Завантажена модель неповна.' >&2
    return 1
  fi
  mv -f -- "$temp/ggml-$model.bin" "$target"
  rmdir -- "$temp"
}
download_model small-q5_1 1000001
download_model large-v3-turbo-q5_0 500000000
cmake -S whisper.cpp -B whisper.cpp/build -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF -DWHISPER_BUILD_TESTS=OFF -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF
cmake --build whisper.cpp/build --target whisper-cli -j "${JOBS:-4}"
echo 'Локальна модель готова.'
