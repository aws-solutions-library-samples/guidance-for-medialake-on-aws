#!/usr/bin/env bash
# Install the tools one export recipe needs, in the staging build (step 4).
#
#   scripts/model_runtime/recipe_setup.sh <recipe-id>
#
# Each recipe's tool versions are exact (scripts/audio_model_exports.py EXPORT_REQUIREMENTS):
# the outputs are pinned by SHA-256, so a moved tool fails the pin rather than shipping
# different bytes. qwen-lora-gguf also needs llama.cpp's converter and a built
# `llama-quantize`, taken from the llama-cpp-python 0.3.35 sdist (hash-checked) that the
# intent-router image serves with.
set -euo pipefail
RECIPE="${1:?usage: recipe_setup.sh <recipe-id>}"
case "$RECIPE" in *[!a-z0-9-]*) echo "ERROR: unsafe recipe id '$RECIPE'"; exit 1 ;; esac

REQS=$(python -c "import sys; sys.path.insert(0, 'scripts'); import audio_model_exports as e; print(e.requirements_for('$RECIPE'))")
echo "=== export tools for $RECIPE ($REQS) ==="
if [ "$RECIPE" = "qwen-lora-gguf" ]; then
  # CPU torch: the merge runs on CPU and the CUDA wheels are gigabytes.
  python -m pip install --quiet --no-cache-dir --index-url https://download.pytorch.org/whl/cpu \
    "$(grep -E '^torch==' "$REQS")"
fi
python -m pip install --quiet --no-cache-dir -r "$REQS"

if [ "$RECIPE" = "qwen-lora-gguf" ]; then
  LLAMA_DIR="${LLAMA_CPP_DIR:-/opt/llama.cpp}"
  SDIST_SHA256=1139dbb54509074b70893fab8554e3b079aa9f4d312058ce4018ef0019e3de12
  dnf install -y -q cmake gcc gcc-c++ make >/dev/null
  curl -sSfL -o /tmp/lcp.tgz \
    https://files.pythonhosted.org/packages/source/l/llama_cpp_python/llama_cpp_python-0.3.35.tar.gz
  echo "$SDIST_SHA256  /tmp/lcp.tgz" | sha256sum -c -
  mkdir -p "$LLAMA_DIR"
  tar xzf /tmp/lcp.tgz -C "$LLAMA_DIR" --strip-components=3 llama_cpp_python-0.3.35/vendor/llama.cpp
  cmake -S "$LLAMA_DIR" -B "$LLAMA_DIR/build" -DGGML_NATIVE=OFF -DLLAMA_BUILD_TESTS=OFF \
    -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_SERVER=OFF -DLLAMA_CURL=OFF \
    -DCMAKE_BUILD_TYPE=Release >/dev/null
  cmake --build "$LLAMA_DIR/build" --target llama-quantize -j"$(nproc)" >/dev/null
  python -m pip install --quiet --no-cache-dir "$LLAMA_DIR/gguf-py"
  rm -f /tmp/lcp.tgz
  echo "llama.cpp ready at $LLAMA_DIR"
fi
