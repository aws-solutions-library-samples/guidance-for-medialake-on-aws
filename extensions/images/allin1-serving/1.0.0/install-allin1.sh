#!/usr/bin/env bash
#
# Install All-In-One (allin1) and its two undeclared/foreign dependencies, without
# disturbing the torch the Dockerfile pinned.
#
# WHY A SCRIPT AND NOT `RUN` BLOCKS
#
# Same reason as demucs-serving: heredocs in `RUN` are a BuildKit-frontend feature needing
# `# syntax=docker/dockerfile:1.4`, and buildspec-pipeline-node-images.yml invokes a plain
# `docker build` with no syntax directive. Under the classic builder the heredoc body is
# parsed as Dockerfile instructions and the build fails on `unknown instruction`.
#
# THREE DEPENDENCIES THAT PIP CANNOT RESOLVE ON ITS OWN
#
# 1. NATTEN — a HARD import, not an accelerator: allin1's DiNAT backbone does
#    `from natten.functional import natten1dav, natten1dqkrpb, natten2dav, natten2dqkrpb`
#    at module import, so the model cannot even be constructed without it. Those four
#    names are the PRE-0.17 NATTEN API; 0.15.1 is the last release that exposes them.
#    NATTEN publishes no wheels to PyPI — only an sdist that compiles against a specific
#    torch ABI and needs nvcc — so the wheel comes from the pinned GitHub release asset.
#    allin1 declares natten only for Darwin, so on Linux nothing installs it at all.
#
# 2. madmom — allin1's spectrogram stage imports `madmom.audio.*`, and madmom appears
#    NOWHERE in allin1's declared dependencies. A full pip resolve therefore installs a
#    complete-looking allin1 that dies at the first analysis. Upstream's own README says
#    to install it from git, because the PyPI release (0.16.1) predates the NumPy
#    compatibility fixes; this pins the COMMIT rather than tracking that branch's HEAD, so
#    the image is reproducible.
#
# 3. allin1 itself, pinned exactly, under a constraints file.
#
# (1.0.2: the install is now a hash-locked --no-deps install of requirements.lock, so
# nothing can move torch; the check at the end still proves it. The notes below describe
# 1.0.1's constrained install and are kept for the history.)
#
# THE CONSTRAINTS FILE IS WHAT PROTECTS THAT TORCH
#
# allin1 pulls demucs, which declares `torch>=2.1`, and librosa, which pulls numba/numpy.
# Letting pip resolve those freely replaces the pinned `2.2.0+cu118` build with whatever
# the default index offers — which here does not merely mean silent CPU inference, it
# breaks NATTEN outright, because NATTEN's compiled extension is bound to that exact torch
# ABI. The pinned versions are READ FROM THE IMAGE rather than restated here, so changing
# the Dockerfile's torch pin cannot leave a stale constraint behind.
set -euo pipefail

ALLIN1_VERSION="${ALLIN1_VERSION:?ALLIN1_VERSION must be set by the Dockerfile}"
MADMOM_COMMIT="${MADMOM_COMMIT:?MADMOM_COMMIT must be set by the Dockerfile}"
MADMOM_SHA256="${MADMOM_SHA256:?MADMOM_SHA256 must be set by the Dockerfile}"
MADMOM_MODELS_INIT="${MADMOM_MODELS_INIT:-/tmp/madmom_models_init.py}"
LOCK_FILE="${LOCK_FILE:-/tmp/requirements.lock}"
BUILD_LOCK="${BUILD_LOCK:-/tmp/build.lock}"

grep -q "^allin1==$ALLIN1_VERSION " "$LOCK_FILE" \
    || { echo "lock does not pin allin1==$ALLIN1_VERSION" >&2; exit 1; }

echo "=== build requirements (hash-locked) ==="
pip install --no-cache-dir --require-hashes -r "$BUILD_LOCK"

echo "=== madmom from its hash-checked archive, without the model submodule ==="
# The GitHub archive omits the `madmom/models` submodule (CC BY-NC-SA 4.0 model files); an
# empty first-party package stands in for it (src/madmom_models_init.py). The wheel built
# here is installed by the hash recorded at build time, so pip still runs --require-hashes.
MADMOM_URL="https://github.com/CPJKU/madmom/archive/${MADMOM_COMMIT}.tar.gz"
python - "$MADMOM_URL" /tmp/madmom.tar.gz <<'PYD'
import sys, urllib.request
urllib.request.urlretrieve(sys.argv[1], sys.argv[2])
PYD
echo "${MADMOM_SHA256}  /tmp/madmom.tar.gz" | sha256sum -c -
mkdir -p /tmp/madmom && tar xzf /tmp/madmom.tar.gz -C /tmp/madmom --strip-components=1
mkdir -p /tmp/madmom/madmom/models
cp "${MADMOM_MODELS_INIT}" /tmp/madmom/madmom/models/__init__.py
pip wheel --no-cache-dir --no-deps --no-build-isolation --wheel-dir /tmp/wheels /tmp/madmom
WHEEL=$(ls /tmp/wheels/madmom-*.whl)
printf '%s --hash=sha256:%s\n' "$WHEEL" "$(sha256sum "$WHEEL" | cut -d' ' -f1)" >/tmp/wheels/local.lock
cat /tmp/wheels/local.lock

echo "=== torch, NATTEN, allin1, boto3 (hash-locked, no index resolution) ==="
# --no-deps: the lock is the whole closure, so a missing dependency fails the import check
# below instead of being resolved at build time. --no-build-isolation: the sdists (madmom's
# Cython extension among them) build against the hash-locked build requirements above.
pip install --no-cache-dir --require-hashes --no-deps --no-build-isolation -r "$LOCK_FILE"
pip install --no-cache-dir --require-hashes --no-deps --no-index -r /tmp/wheels/local.lock
rm -rf /tmp/madmom /tmp/madmom.tar.gz /tmp/wheels

# The torch the lock pins, without its local segment, for the check below.
CONSTRAINTS=/tmp/allin1-constraints.txt
grep -oE '^torch==[0-9.]+' "$LOCK_FILE" >"$CONSTRAINTS"
cat "$CONSTRAINTS"

echo "=== import checks ==="
# Each of these is a real failure mode that a plain `import allin1` would NOT catch:
#   * natten.functional's four legacy names — the whole reason 0.15.1 is pinned;
#   * allin1.models.dinat — the module that performs that import;
#   * madmom.audio.spectrogram — the undeclared dependency;
#   * demucs.separate — allin1 shells out to it on a demix-cache MISS, and a container
#     that cannot fall back would turn a cache-layout regression into a crash instead of
#     the (still wrong, but recoverable) re-separation the AC forbids.
python - <<'PY'
import allin1
import allin1.models.dinat  # noqa: F401  -- the NATTEN importer
import demucs.separate  # noqa: F401
import madmom.audio.spectrogram  # noqa: F401
from natten.functional import (  # noqa: F401
    natten1dav,
    natten1dqkrpb,
    natten2dav,
    natten2dqkrpb,
)

print("allin1", getattr(allin1, "__version__", "(no __version__)"))
PY

echo "=== verifying the constraint held ==="
python - "$CONSTRAINTS" <<'PY'
import pathlib
import sys

import torch

# `torch.cuda.is_available()` cannot be checked at build time (no GPU in CodeBuild), so
# the invariant asserted is the checkable one that actually breaks: torch is still the
# `2.2.0+cu118` build the Dockerfile pinned. A different wheel satisfies `import torch`
# and then either runs on CPU or, more likely here, breaks NATTEN's compiled extension
# outright — that ABI binding is the whole reason torch 2.2 is pinned.
want = dict(
    line.split("==")
    for line in pathlib.Path(sys.argv[1]).read_text().split()
)
got = torch.__version__.split("+")[0]
if got != want["torch"]:
    raise SystemExit(
        f"torch was replaced during install: the Dockerfile pinned {want['torch']}, the "
        f"image now has {got}. That breaks NATTEN's compiled ABI and can silently move "
        f"inference to CPU on a GPU instance."
    )

import numpy

print("torch", torch.__version__, "/ numpy", numpy.__version__, "- constraint held")
PY
