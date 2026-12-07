"""Shared-utilities and backend code signs platform calls through ``sign_platform_request``.

The custom authorizer refuses a service call that has no ``X-ML-Identity-Proof``
(``INVALID_SIGNATURE``). A caller that adds only the caller proof and SigV4-signs by
hand is refused on every call, and the Schema client then fails closed, holding every
governed write as a candidate. ``sign_platform_request`` mints the identity proof, adds
the caller proof and signs, so these trees must not call ``add_caller_proof`` directly.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]

#: Trees that import the shared-utilities layer and so can use the shared signer.
SCANNED = ("backend/src", "layers/shared-utilities/python/shared_utilities")

#: The signer itself and the module that defines the caller proof.
ALLOWED = {
    "layers/shared-utilities/python/shared_utilities/service_signing.py",
    "layers/shared-utilities/python/shared_utilities/caller_proof.py",
}

_SKIP_PARTS = {"node_modules", ".venv", "cdk.out", "build", "dist", "__pycache__", "tests"}
_CALL = re.compile(r"\badd_caller_proof\(")


def test_no_bare_add_caller_proof_call_sites():
    offenders = []
    for root in SCANNED:
        for path in (REPO / root).rglob("*.py"):
            rel = path.relative_to(REPO).as_posix()
            if rel in ALLOWED or _SKIP_PARTS & set(path.relative_to(REPO).parts):
                continue
            if _CALL.search(path.read_text(encoding="utf-8")):
                offenders.append(rel)
    assert not offenders, (
        "sign through shared_utilities.service_signing.sign_platform_request, which adds "
        f"the identity proof the authorizer requires: {offenders}"
    )
