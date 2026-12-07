"""1.0.0: every platform call carries a caller proof inside the SigV4 signature.

The API authorizer accepts connector-worker only from a connector role whose
MediaLakeServiceCaller tag names it, for the role's TenantId (service-caller-proof
design, section 9). The proof sits beside the identity proof (``X-ML-Identity-Proof``).
"""

from __future__ import annotations

from pathlib import Path

from botocore.credentials import Credentials
from identity_proof import IDENTITY_PROOF_HEADER, clear_identity_proof_cache
from platform_api import Platform

API = "https://abc123.execute-api.us-east-1.amazonaws.com/v1"


def test_a_platform_call_sends_a_signed_caller_proof():
    clear_identity_proof_cache()
    platform = Platform(
        base_url=API,
        tenant_id="t-1",
        connector_id="c-1",
        credentials=lambda: Credentials("AKIATAMSROLE", "secret", "token"),
        region="us-east-1",
    )
    headers = {
        k.lower(): v
        for k, v in platform._signed_headers("POST", f"{API}/assets", b"{}").items()
    }
    assert "AKIATAMSROLE" in headers["x-ml-caller-proof"]
    signed = headers["authorization"].split("SignedHeaders=")[1].split(",")[0].split(";")
    assert "x-ml-caller-proof" in signed
    assert IDENTITY_PROOF_HEADER.lower() in signed


def _shared_module() -> Path | None:
    """In the repo above this file, or under CodeBuild's source dir (the build copies
    this version's directory elsewhere before testing)."""
    import os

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
