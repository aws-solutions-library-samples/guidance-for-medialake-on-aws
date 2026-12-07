"""G20 — every external base image is pinned by digest in the base-image lock.

``layers/build_config/base-images.lock.json`` records the digest each external
``FROM`` under ``extensions/`` is built on; the image buildspec pulls that digest and
fails a build whose Dockerfile names a reference the lock does not hold. This gate is
the static half, so the failure is a lint finding on the change that introduced it
rather than a failed deploy:

- every external ``FROM`` (not a build argument, a stage alias, ``scratch`` or an
  ``@sha256:`` reference) is in the lock;
- every lock digest is ``sha256:`` + 64 hex and every entry has a ``resolved_at``;
- no lock entry is unused.

Fix a finding with ``python3 scripts/bump-base-images.py`` (never by hand).
"""

from __future__ import annotations

from . import common
from .common import GateResult
from .gates_release import Context


def gate_g20_base_image_lock(ctx: Context) -> GateResult:  # noqa: ARG001 — gate signature
    result = GateResult(
        "G20", "every external FROM is pinned in base-images.lock.json; no unused entry"
    )
    lock = common.base_image_lock()
    result.checked = len(lock.dockerfiles(common.REPO_ROOT))
    for path, message in lock.check(common.REPO_ROOT):
        result.add(path, message)
    return result
