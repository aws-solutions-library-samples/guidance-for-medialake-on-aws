#!/usr/bin/env bash
#
# Install demucs into the AWS PyTorch GPU DLC without disturbing the DLC's torch.
#
# WHY A SCRIPT AND NOT A `RUN` BLOCK
#
# The natural way to write this is a heredoc inside `RUN`, and it does not work here:
# heredocs in `RUN` are a BuildKit-frontend feature that needs `# syntax=docker/dockerfile:1.4`,
# and buildspec-pipeline-node-images.yml invokes a plain `docker build` with no syntax
# directive and no DOCKER_BUILDKIT. Under the classic builder the `RUN` ends at the first
# newline, the heredoc body is then parsed as Dockerfile instructions, and the build fails
# on something like `unknown instruction: IMPORT`. Inside a shell script a heredoc is
# ordinary shell, so the logic lives here and the Dockerfile just runs it.
#
# WHAT IT GUARDS AGAINST
#
# demucs declares a torch RANGE. Letting pip resolve that range replaces the DLC's
# CUDA-matched torch with a generic PyPI wheel, and the container then runs separation on
# CPU while reporting success — silent, and expensive on a GPU instance.
#
# The first attempt at preventing that was `--no-deps` plus a hand-written dependency
# list. It inverted the problem instead of solving it: pip could no longer break torch, but
# the list had to be exactly right forever, and it was not. `sphn` (demucs 4.1.0's audio
# I/O dependency) was missing, so the image built green and every invocation died at
# `import demucs.api` with ModuleNotFoundError. A missing transitive dependency is not
# visible until the model runs.
#
# A constraints file is the right tool: pip resolves the whole graph, including anything
# added between demucs releases, and is simply forbidden from moving torch or torchaudio.
# The pinned versions are READ FROM THE IMAGE rather than restated here, so bumping the
# base image cannot leave a stale pin behind.
set -euo pipefail

DEMUCS_VERSION="${DEMUCS_VERSION:?DEMUCS_VERSION must be set by the Dockerfile}"
CONSTRAINTS=/tmp/demucs-constraints.txt

echo "=== recording the DLC's torch stack as pip constraints ==="
python - >"$CONSTRAINTS" <<'PY'
import torch
import torchaudio

# Strip the local version segment (`2.4.0+cu124` -> `2.4.0`): pip cannot satisfy a
# constraint naming a local version from the public index, and the constraint's job is to
# stop a RESOLUTION, not to reinstall anything.
print("torch==" + torch.__version__.split("+")[0])
print("torchaudio==" + torchaudio.__version__.split("+")[0])
PY
cat "$CONSTRAINTS"

echo "=== pip install demucs==$DEMUCS_VERSION (hash-locked) ==="
LOCK_FILE="${LOCK_FILE:-/tmp/requirements.lock}"
grep -q "^demucs==$DEMUCS_VERSION " "$LOCK_FILE" \
    || { echo "lock does not pin demucs==$DEMUCS_VERSION" >&2; exit 1; }
# every artifact is verified against its SHA-256 in the lock; --no-deps means nothing
# outside the lock is resolved, so the DLC's torch stays (checked again below).
# The CVE packages (see release.yaml) install from the same lock, so a `pip check` taken
# before and after the install is compared: the DLC already ships conflicts, so the exit code is
# ignored, and the build fails only if this install introduces a NEW one.
pip check >/tmp/pipcheck-before.txt 2>&1 || true
pip install --no-cache-dir --require-hashes --no-deps -r "$LOCK_FILE"
pip check >/tmp/pipcheck-after.txt 2>&1 || true
python - /tmp/pipcheck-before.txt /tmp/pipcheck-after.txt <<'CHECK'
import pathlib
import sys

before = set(pathlib.Path(sys.argv[1]).read_text().splitlines())
new = [line for line in pathlib.Path(sys.argv[2]).read_text().splitlines() if line not in before]
if new:
    raise SystemExit("the locked install introduced new dependency conflicts:\n  " + "\n  ".join(new))
print("pip check: no new conflicts")
CHECK
rm -f /tmp/pipcheck-before.txt /tmp/pipcheck-after.txt

# CTR-102: the DLC ships Werkzeug 3.1.8; the lock replaces it with 3.1.9. Fail if the DLC copy survived.
python -c "import importlib.metadata as m, sys; v=m.version('werkzeug'); sys.exit(0 if tuple(map(int, v.split('.')[:3])) >= (3,1,9) else f'werkzeug {v} < 3.1.9')"
echo "werkzeug: at least 3.1.9"

echo "=== import check ==="
# demucs.api is the module that actually failed on the missing `sphn`, so it is the one
# imported here. A bare `import demucs` would have passed even in the broken image.
python -c "import demucs, demucs.api, demucs.separate; print('demucs', demucs.__version__)"

echo "=== verifying the constraint held ==="
python - "$CONSTRAINTS" <<'PY'
import pathlib
import sys

import torch
import torchaudio

# `torch.cuda.is_available()` cannot be checked at build time (no GPU in CodeBuild), so
# the invariant asserted is the one that IS checkable and is the one that breaks: that
# torch is still the build the DLC shipped. A generic PyPI wheel satisfies `import torch`
# and then quietly runs on CPU at inference time.
want = dict(
    line.split("==")
    for line in pathlib.Path(sys.argv[1]).read_text().split()
)
for module, name in ((torch, "torch"), (torchaudio, "torchaudio")):
    got = module.__version__.split("+")[0]
    if got != want[name]:
        raise SystemExit(
            f"{name} was replaced during the demucs install: the DLC shipped "
            f"{want[name]}, the image now has {got}. That silently moves inference "
            f"to CPU on a GPU instance."
        )

print("torch", torch.__version__, "/ torchaudio", torchaudio.__version__, "- constraint held")
PY
