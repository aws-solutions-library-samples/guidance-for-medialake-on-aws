#!/usr/bin/env bash
#
# Install the hash-locked stack the vendored SeedVR2 code needs into the AWS PyTorch GPU DLC
# without moving the DLC's torch (the same rule as hf-diffusers-serving's installer).
#
# requirements.lock holds every package with its SHA-256 and leaves out torch, torchvision,
# triton and the CUDA wheels; pip runs with --require-hashes --no-deps, so nothing outside the
# lock is resolved. The checks after the install are the ones that matter on a GPU endpoint:
# torch is still the DLC's CUDA build, and everything the vendored modules import is present.
set -euo pipefail

LOCK_FILE="${LOCK_FILE:-/tmp/requirements.lock}"
DIFFUSERS_VERSION="${DIFFUSERS_VERSION:?DIFFUSERS_VERSION must be set by the Dockerfile}"

grep -q "^diffusers==$DIFFUSERS_VERSION " "$LOCK_FILE" \
    || { echo "lock does not pin diffusers==$DIFFUSERS_VERSION" >&2; exit 1; }

before="$(python -c 'import torch; print(torch.__version__)')"
echo "=== DLC torch $before ==="

pip install --no-cache-dir --require-hashes --no-deps -r "$LOCK_FILE"

echo "=== checks ==="
python - "$before" "$DIFFUSERS_VERSION" <<'PY'
import sys

import av
import diffusers
import einops
import omegaconf
import rotary_embedding_torch  # noqa: F401
import torch
import torchvision

before, want = sys.argv[1], sys.argv[2]
if torch.__version__ != before:
    raise SystemExit(f"torch moved from {before} to {torch.__version__}: inference would leave CUDA")
if "+cu" not in torch.__version__ and not torch.version.cuda:
    raise SystemExit(f"torch {torch.__version__} is not a CUDA build")
if diffusers.__version__ != want:
    raise SystemExit(f"diffusers is {diffusers.__version__}, not {want}")
if "libx264" not in av.codecs_available:
    raise SystemExit("PyAV's FFmpeg has no libx264 encoder")
print("torch", torch.__version__, "cuda", torch.version.cuda, "/ torchvision",
      torchvision.__version__, "/ diffusers", diffusers.__version__, "/ av", av.__version__)
PY
