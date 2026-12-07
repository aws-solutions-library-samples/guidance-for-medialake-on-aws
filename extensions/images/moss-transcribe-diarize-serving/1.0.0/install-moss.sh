#!/usr/bin/env bash
#
# Install transformers 5.x, the MOSS-Transcribe-Diarize package, and soundfile into the AWS
# PyTorch GPU DLC WITHOUT disturbing the DLC's torch.
#
# WHY A SCRIPT AND NOT A `RUN` BLOCK
#
# The natural way to write this is a heredoc inside `RUN`, and it does not work here:
# heredocs in `RUN` are a BuildKit-frontend feature that needs `# syntax=docker/dockerfile:1.4`,
# and the pipeline-node image build invokes a plain `docker build` with no syntax directive
# and no DOCKER_BUILDKIT. Under the classic builder the `RUN` ends at the first newline and
# the heredoc body is parsed as Dockerfile instructions, failing the build. Inside a shell
# script a heredoc is ordinary shell, so the logic lives here and the Dockerfile runs it.
# (Same decision as demucs-serving's install-demucs.sh.)
#
# WHAT IT GUARDS AGAINST
#
# The MOSS pyproject's CORE dependencies do not pin torch — only its OPTIONAL `torch-runtime`
# extra wants `torch>=2.8`, and that extra is deliberately NOT installed, so the DLC's torch
# 2.6 is kept. transformers 5.6's core likewise needs only `torch>=2.4` (torch is an extra
# there too). So neither install SHOULD move torch. But `pip install <git>` resolves the
# whole graph, and a transitive dependency could still pull a torch that satisfies some
# range and silently replaces the DLC's CUDA-matched build, which then runs inference on a
# generic wheel. A constraints file forbids pip from moving torch/torchaudio while letting it
# resolve everything else — the same tool demucs-serving uses, for the same reason. The
# pinned torch versions are READ FROM THE IMAGE rather than restated, so bumping the base
# image cannot leave a stale pin behind.
set -euo pipefail

TRANSFORMERS_VERSION="${TRANSFORMERS_VERSION:?TRANSFORMERS_VERSION must be set by the Dockerfile}"
MOSS_COMMIT="${MOSS_COMMIT:?MOSS_COMMIT must be set by the Dockerfile}"
CONSTRAINTS=/tmp/moss-constraints.txt

echo "=== recording the DLC's torch stack as pip constraints ==="
python - >"$CONSTRAINTS" <<'PY'
import torch
import torchaudio

# Strip the local version segment (`2.6.0+cu124` -> `2.6.0`): pip cannot satisfy a
# constraint naming a local version from the public index, and the constraint's job is to
# STOP a resolution from moving torch, not to reinstall anything.
print("torch==" + torch.__version__.split("+")[0])
print("torchaudio==" + torchaudio.__version__.split("+")[0])
PY
cat "$CONSTRAINTS"

LOCK_FILE="${LOCK_FILE:-/tmp/requirements.lock}"

echo "=== checking the lock names the reviewed versions ==="
# The Dockerfile's pins and the lock must agree, or a stale lock would be installed silently.
grep -q "^transformers==$TRANSFORMERS_VERSION " "$LOCK_FILE" \
    || { echo "lock does not pin transformers==$TRANSFORMERS_VERSION" >&2; exit 1; }
grep -q "^moss-transcribe-diarize @ .*/$MOSS_COMMIT.tar.gz" "$LOCK_FILE" \
    || { echo "lock does not pin MOSS at $MOSS_COMMIT" >&2; exit 1; }

echo "=== pip install --require-hashes --no-deps -r $LOCK_FILE ==="
# every artifact pip installs is verified against its SHA-256 in the lock, and
# --no-deps means a dependency missing from the lock fails the import check below instead of
# being resolved from the index at build time. torch/torchaudio are not in the lock, so the
# DLC's CUDA build is never touched; the constraint check below still proves it.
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

echo "=== import check ==="
# Import the exact surface serve.py uses — a missing transitive dependency is invisible until
# import, which is the failure mode demucs-serving hit with `sphn`.
python -c "import soundfile; from moss_transcribe_diarize import parse_transcript; from moss_transcribe_diarize.inference_utils import build_transcription_messages, generate_transcription, resolve_device; import transformers; print('transformers', transformers.__version__)"

echo "=== verifying the constraint held ==="
python - "$CONSTRAINTS" <<'PY'
import pathlib
import sys

import torch
import torchaudio

# `torch.cuda.is_available()` cannot be checked at build time (no GPU in CodeBuild), so the
# invariant asserted is the checkable one that would break: that torch is still the build the
# DLC shipped. A generic PyPI wheel satisfies `import torch` and then quietly runs on CPU.
want = dict(
    line.split("==")
    for line in pathlib.Path(sys.argv[1]).read_text().split()
)
for module, name in ((torch, "torch"), (torchaudio, "torchaudio")):
    got = module.__version__.split("+")[0]
    if got != want[name]:
        raise SystemExit(
            f"{name} was replaced during the MOSS install: the DLC shipped {want[name]}, "
            f"the image now has {got}. That silently moves inference to CPU on a GPU instance."
        )

print("torch", torch.__version__, "/ torchaudio", torchaudio.__version__, "- constraint held")
PY
