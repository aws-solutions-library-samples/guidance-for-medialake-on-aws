"""3.7.0: Asset Service calls carry a caller proof inside their signature.

The custom authorizer accepts connector-worker only from a connector role whose
MediaLakeServiceCaller tag names it, for the role's TenantId (service-caller-proof
design, section 9). The connector attaches whatever shared-utilities layer it was
created with, so it ships its own copy of caller_proof.py; a test keeps it equal.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

API = "https://abc123.execute-api.us-east-1.amazonaws.com/v1"


def _send(h):
    captured = {}

    class _Resp:
        status = 200

        def read(self):
            return b"{}"

    def _fake_urlopen(req, timeout=None):
        captured["headers"] = {k.lower(): v for k, v in req.headers.items()}
        return _Resp()

    creds = {
        "AWS_ACCESS_KEY_ID": "AKIACONNECTOR",
        "AWS_SECRET_ACCESS_KEY": "secret",
        "AWS_SESSION_TOKEN": "token",
        "AWS_DEFAULT_REGION": "us-east-1",
    }
    with (
        patch.object(h.worker_runtime, "ASSET_SERVICE_URL", API),
        patch.dict(os.environ, creds),
        patch("urllib.request.urlopen", _fake_urlopen),
    ):
        h.asset_client._asset_service_request("GET", "/assets/a1", None)
    return captured["headers"]


def test_an_asset_service_call_carries_a_signed_proof():
    import src.handler as h

    headers = _send(h)
    proof = headers["x-ml-caller-proof"]
    assert proof.startswith("https://sts.us-east-1.amazonaws.com/?") and "AKIACONNECTOR" in proof
    signed = headers["authorization"].split("SignedHeaders=")[1].split(",")[0].split(";")
    assert "x-ml-caller-proof" in signed


def _shared_module() -> Path | None:
    """The shared module: in the repo above this file, or in CodeBuild's source dir.

    The connector build copies this version's directory elsewhere before testing,
    so a fixed number of parents does not reach the repo root there.
    """
    rel = "layers/shared-utilities/python/shared_utilities/caller_proof.py"
    roots = [Path(os.environ["CODEBUILD_SRC_DIR"])] if os.environ.get("CODEBUILD_SRC_DIR") else []
    roots += list(Path(__file__).resolve().parents)
    return next((r / rel for r in roots if (r / rel).is_file()), None)


def test_the_caller_proof_copy_matches_shared_utilities():
    import pytest

    shared = _shared_module()
    if shared is None:
        pytest.skip("shared-utilities source is not available here")
    here = Path(__file__).resolve().parents[1] / "src" / "caller_proof.py"
    assert here.read_text() == shared.read_text(), "copy shared_utilities/caller_proof.py over it"
