"""The C2 transport names its caller inside the SigV4 signature.

``POST /agents/runs/{runId}/context`` and ``.../events`` are CUSTOM methods under
``/agents/{proxy+}``. The custom authorizer's IAM strategy authorizes them only
for the ``agents-run-contract`` service, which it reads from ``X-Source-Service``,
so the runtime must send that header and sign it.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from botocore.credentials import Credentials
from fabric_run import SOURCE_SERVICE, SigV4Transport


class _Response:
    status = 202

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def read(self):
        return b'{"acceptedThroughSequence": 0}'


def test_the_c2_call_sends_and_signs_the_run_contract_service_id():
    session = MagicMock()
    session.get_credentials.return_value = Credentials("AKIDEXAMPLE", "secret")
    sent = {}

    def urlopen(request, timeout):
        sent["headers"] = {k.lower(): v for k, v in request.header_items()}
        sent["url"] = request.full_url
        return _Response()

    with (
        patch("boto3.Session", return_value=session),
        patch("urllib.request.urlopen", side_effect=urlopen),
    ):
        status, body = SigV4Transport("https://api.example.com/v1").post(
            "/agents/runs/r1/events", {"batchSequence": 0}, {"X-ML-Forwarded-Token": "t"}
        )

    assert status == 202
    assert body == {"acceptedThroughSequence": 0}
    assert sent["url"] == "https://api.example.com/v1/agents/runs/r1/events"
    assert SOURCE_SERVICE == "agents-run-contract"
    assert sent["headers"]["x-source-service"] == "agents-run-contract"
    authorization = sent["headers"]["authorization"]
    assert authorization.startswith("AWS4-HMAC-SHA256 ")
    signed = authorization.split("SignedHeaders=", 1)[1].split(",", 1)[0].split(";")
    assert "x-source-service" in signed


def _post(base="https://abc123.execute-api.us-east-1.amazonaws.com/v1", path="/agents/runs/r1/events"):
    session = MagicMock()
    session.get_credentials.return_value = Credentials("AKIDEXAMPLE", "secret", "token")
    sent = {}

    def urlopen(request, timeout):
        sent["headers"] = {k.lower(): v for k, v in request.header_items()}
        return _Response()

    with (
        patch("boto3.Session", return_value=session),
        patch("urllib.request.urlopen", side_effect=urlopen),
    ):
        SigV4Transport(base).post(path, {"batchSequence": 0}, {"X-ML-Forwarded-Token": "t"})
    return sent["headers"]


def test_the_c2_call_carries_an_identity_proof_for_its_host():
    """A REQUEST authorizer never sees the SigV4 signature: the caller is the role an
    ``X-ML-Identity-Proof`` verifies, minted for the host the call goes to."""
    from identity_proof import AUDIENCE_HEADER, clear_identity_proof_cache

    clear_identity_proof_cache()
    headers = _post("https://api.example.com/v1", "/agents/runs/r1/context")

    proof = headers["x-ml-identity-proof"]
    assert "GetCallerIdentity" in proof
    assert AUDIENCE_HEADER in proof.lower()


def test_the_c2_call_sends_a_caller_proof_bound_to_this_api_and_signs_it():
    # service-caller-proof design, section 2: a presigned GetCallerIdentity for
    # this region's STS, with the audience naming this REST API, inside the
    # request's own signature.
    from urllib.parse import parse_qs, urlsplit

    headers = _post()
    proof = headers["x-ml-caller-proof"]
    parts = urlsplit(proof)
    assert parts.netloc == "sts.us-east-1.amazonaws.com"
    q = parse_qs(parts.query)
    assert q["Action"] == ["GetCallerIdentity"]
    assert "x-ml-audience" in q["X-Amz-SignedHeaders"][0].split(";")
    signed = headers["authorization"].split("SignedHeaders=", 1)[1].split(",", 1)[0].split(";")
    assert "x-ml-caller-proof" in signed


def test_a_proof_is_reused_until_it_is_due_for_renewal():
    import fabric_run

    fabric_run._PROOFS.clear()
    first = _post()["x-ml-caller-proof"]
    assert _post()["x-ml-caller-proof"] == first


def test_the_caller_proof_module_is_the_shared_one():
    from pathlib import Path

    here = Path(__file__).resolve().parents[1] / "src" / "caller_proof.py"
    shared = (
        Path(__file__).resolve().parents[5]
        / "layers/shared-utilities/python/shared_utilities/caller_proof.py"
    )
    assert here.read_text() == shared.read_text()
