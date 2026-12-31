#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
[[ "$(uname -s)" == Linux && "$(uname -m)" == x86_64 ]] || {
  echo "Цей пакет призначено для Linux x86_64." >&2; exit 1;
}
command -v curl >/dev/null || { echo "Потрібен curl." >&2; exit 1; }
command -v sha256sum >/dev/null || { echo "Потрібен sha256sum." >&2; exit 1; }
if [[ ! -x llama-b13866/llama-completion ]]; then
  archive="$(mktemp)"
  trap 'rm -f "$archive"' EXIT
  curl -fL --retry 3 -o "$archive" https://github.com/ggml-org/llama.cpp/releases/download/b13866/llama-b13866-bin-ubuntu-x64.tar.gz
  echo "d08b17a5361a6588b59d56caddc4d4677d2cb86c7857328612577e095db7e243  $archive" | sha256sum -c -
  tar -xzf "$archive"
fi
mkdir -p models
model=models/Qwen3-1.7B-Q4_K_M.gguf
if [[ ! -f "$model" ]]; then
  curl -fL --retry 3 -o "$model.part" https://huggingface.co/unsloth/Qwen3-1.7B-GGUF/resolve/main/Qwen3-1.7B-Q4_K_M.gguf
  echo "b139949c5bd74937ad8ed8c8cf3d9ffb1e99c866c823204dc42c0d91fa181897  $model.part" | sha256sum -c -
  mv "$model.part" "$model"
fi
echo "Локальна модель готова."
