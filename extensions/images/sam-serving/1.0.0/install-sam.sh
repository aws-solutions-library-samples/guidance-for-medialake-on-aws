#!/usr/bin/env bash
#
# Install the hash-locked transformers stack into the AWS PyTorch GPU DLC without moving the
# DLC's torch (the same rule as hf-diffusers-serving's installer).
#
# requirements.lock holds every package with its SHA-256 and leaves out torch, torchvision,
# triton and the CUDA wheels; pip runs with --require-hashes --no-deps, so nothing outside the
# lock is resolved. The checks after the install are the ones that matter on a GPU endpoint:
# torch is still the DLC's CUDA build, and the SAM classes serve.py loads exist.
set -euo pipefail

LOCK_FILE="${LOCK_FILE:-/tmp/requirements.lock}"
TRANSFORMERS_VERSION="${TRANSFORMERS_VERSION:?TRANSFORMERS_VERSION must be set by the Dockerfile}"

grep -q "^transformers==$TRANSFORMERS_VERSION " "$LOCK_FILE" \
    || { echo "lock does not pin transformers==$TRANSFORMERS_VERSION" >&2; exit 1; }

before="$(python -c 'import torch; print(torch.__version__)')"
echo "=== DLC torch $before ==="

pip install --no-cache-dir --require-hashes --no-deps -r "$LOCK_FILE"

echo "=== checks ==="
python - "$before" "$TRANSFORMERS_VERSION" <<'PY'
import sys

import torch
import torchvision
import transformers

before, want = sys.argv[1], sys.argv[2]
if torch.__version__ != before:
    raise SystemExit(f"torch moved from {before} to {torch.__version__}: inference would leave CUDA")
if "+cu" not in torch.__version__ and not torch.version.cuda:
    raise SystemExit(f"torch {torch.__version__} is not a CUDA build")
if transformers.__version__ != want:
    raise SystemExit(f"transformers is {transformers.__version__}, not {want}")
for name in ("Sam2Model", "Sam2Processor", "Sam3Model", "Sam3Processor", "pipeline"):
    getattr(transformers, name)
print("torch", torch.__version__, "cuda", torch.version.cuda, "/ torchvision",
      torchvision.__version__, "/ transformers", transformers.__version__)
PY
