"""The caller proof: a presigned sts:GetCallerIdentity URL the authorizer runs.

, section 2. The
STS call is injected, so these tests make no network call; one test signs a real
presigned URL with botocore and checks that the verifier accepts its shape.
"""

from __future__ import annotations

import time
from urllib.parse import urlencode

import pytest
from shared_utilities.caller_proof import (
    AUDIENCE_HEADER,
    CallerProofVerifier,
    ProofRejectedError,
    ProofUnavailableError,
    presign_caller_proof,
)

REGION = "us-east-1"
API_ID = "api123"
ACCOUNT = "123456789012"
NOW = 1_794_500_000.0
ARN = f"arn:aws:sts::{ACCOUNT}:assumed-role/m2-dev-agents-runtime-role/sess-1"


def _amz(ts: float) -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(ts))


def _url(**over) -> str:
    q = {
        "Action": "GetCallerIdentity",
        "Version": "2011-06-15",
        "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
        "X-Amz-Credential": f"ASIAEXAMPLE/20261112/{REGION}/sts/aws4_request",
        "X-Amz-Date": _amz(NOW - 10),
        "X-Amz-Expires": "300",
        "X-Amz-SignedHeaders": f"host;{AUDIENCE_HEADER}",
        "X-Amz-Signature": "ab" * 32,
        "X-Amz-Security-Token": "tok",
    }
    host = over.pop("_host", f"sts.{REGION}.amazonaws.com")
    scheme = over.pop("_scheme", "https")
    path = over.pop("_path", "/")
    q.update({k: v for k, v in over.items() if v is not None})
    for k in [k for k, v in over.items() if v is None]:
        q.pop(k, None)
    return f"{scheme}://{host}{path}?{urlencode(q)}"


class FakeSts:
    def __init__(self, answer=(200, ARN)):
        self.calls: list[tuple[str, dict]] = []
        self.answer = answer

    def __call__(self, url, headers):
        self.calls.append((url, dict(headers)))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def _verifier(sts=None, **kw) -> CallerProofVerifier:
    return CallerProofVerifier(
        region=REGION,
        rest_api_id=API_ID,
        account_id=ACCOUNT,
        fetch=sts or FakeSts(),
        clock=lambda: NOW,
        **kw,
    )


def test_a_valid_proof_answers_the_role():
    sts = FakeSts()
    caller = _verifier(sts).verify(_url())
    assert (caller.account, caller.role_name) == (ACCOUNT, "m2-dev-agents-runtime-role")
    ((url, headers),) = sts.calls
    assert url == _url()
    # The audience is sent by the verifier, so STS checks it is the one signed.
    assert headers == {AUDIENCE_HEADER: f"medialake-api:{API_ID}"}


def test_a_verified_proof_is_cached_until_it_expires():
    sts = FakeSts()
    v = _verifier(sts)
    v.verify(_url())
    v.verify(_url())
    assert len(sts.calls) == 1


@pytest.mark.parametrize(
    "over",
    [
        {"_host": "sts.amazonaws.com"},  # the global endpoint
        {"_host": "sts.us-west-2.amazonaws.com"},  # another region
        {"_host": "evil.example.com"},
        {"_host": f"sts.{REGION}.amazonaws.com.evil.com"},
        {"_host": f"sts.{REGION}.amazonaws.com:8443"},
        {"_scheme": "http"},
        {"_path": "/x"},
        {"Action": "AssumeRole"},
        {"Version": "2020-01-01"},
        {"RoleArn": "arn:aws:iam::1:role/x"},  # an unexpected query key
        {"X-Amz-SignedHeaders": "host"},  # audience not signed
        {"X-Amz-Expires": "3600"},
        {"X-Amz-Date": _amz(NOW - 400)},  # too old
        {"X-Amz-Date": _amz(NOW + 120)},  # in the future
        {"X-Amz-Signature": None},
    ],
)
def test_a_malformed_proof_is_refused_without_calling_sts(over):
    sts = FakeSts()
    with pytest.raises(ProofRejectedError):
        _verifier(sts).verify(_url(**over))
    assert sts.calls == []


def test_an_empty_or_oversized_proof_is_refused():
    with pytest.raises(ProofRejectedError):
        _verifier().verify("")
    with pytest.raises(ProofRejectedError):
        _verifier().verify(_url() + "&" + "a" * 5000)


def test_sts_refusing_the_signature_is_a_rejection():
    with pytest.raises(ProofRejectedError):
        _verifier(FakeSts((403, None))).verify(_url())


def test_another_accounts_role_is_refused():
    other = "arn:aws:sts::999999999999:assumed-role/r/s"
    with pytest.raises(ProofRejectedError):
        _verifier(FakeSts((200, other))).verify(_url())


def test_a_user_or_root_arn_is_refused():
    for arn in (f"arn:aws:iam::{ACCOUNT}:user/alice", f"arn:aws:iam::{ACCOUNT}:root"):
        with pytest.raises(ProofRejectedError):
            _verifier(FakeSts((200, arn))).verify(_url())


def test_an_sts_outage_is_a_dependency_fault_not_a_rejection():
    for answer in (TimeoutError(), (500, None), (503, None)):
        with pytest.raises(ProofUnavailableError):
            _verifier(FakeSts(answer)).verify(_url())


def test_a_rejected_proof_is_not_cached():
    sts = FakeSts((403, None))
    v = _verifier(sts)
    for _ in range(2):
        with pytest.raises(ProofRejectedError):
            v.verify(_url())
    assert len(sts.calls) == 2


def test_presign_makes_a_proof_the_verifier_accepts_and_signs_the_audience():
    from botocore.credentials import Credentials

    url = presign_caller_proof(
        Credentials("AKIDEXAMPLE", "secret", "token"), region=REGION, rest_api_id=API_ID
    )
    sts = FakeSts()
    verifier = CallerProofVerifier(
        region=REGION, rest_api_id=API_ID, account_id=ACCOUNT, fetch=sts, clock=time.time
    )
    assert verifier.verify(url).role_name == "m2-dev-agents-runtime-role"
    assert AUDIENCE_HEADER in url.split("X-Amz-SignedHeaders=")[1].split("&")[0]


def test_proof_headers_name_the_api_in_the_url(monkeypatch):
    from botocore.credentials import Credentials
    from shared_utilities import caller_proof

    caller_proof._SOURCES.clear()
    monkeypatch.setattr(
        caller_proof, "_frozen_credentials", lambda: Credentials("AKIDEXAMPLE", "s", "t")
    )
    headers = caller_proof.proof_headers(
        "https://abc123.execute-api.us-west-2.amazonaws.com/v1/models/pricing/rates"
    )
    assert headers[caller_proof.PROOF_HEADER].startswith("https://sts.us-west-2.amazonaws.com/?")
    assert caller_proof.proof_headers("https://example.com/x") == {}


def test_the_rates_transport_sends_a_caller_proof(monkeypatch):
    from unittest.mock import MagicMock, patch

    from botocore.credentials import Credentials
    from shared_utilities import caller_proof, rates

    caller_proof._SOURCES.clear()
    session = MagicMock()
    session.get_credentials.return_value = Credentials("AKIDEXAMPLE", "s", "t")
    session.region_name = "us-east-1"
    monkeypatch.setattr(
        caller_proof, "_frozen_credentials", lambda: Credentials("AKIDEXAMPLE", "s", "t")
    )
    sent = {}

    def get(url, headers, timeout):
        sent.update(headers)
        return MagicMock(json=lambda: {}, raise_for_status=lambda: None)

    with patch("boto3.Session", return_value=session), patch("requests.get", side_effect=get):
        rates._SigV4Transport().get_json(
            "https://abc123.execute-api.us-east-1.amazonaws.com/v1/models/pricing/rates", {}, 5
        )
    assert caller_proof.PROOF_HEADER in sent
    signed = sent["Authorization"].split("SignedHeaders=", 1)[1].split(",", 1)[0].split(";")
    assert caller_proof.PROOF_HEADER.lower() in signed


class FakeShared:
    """A shared cache across authorizer containers (the auth table on Lambda)."""

    def __init__(self, rows=None, fail=False):
        self.rows = dict(rows or {})
        self.fail = fail
        self.puts = []

    def get(self, key):
        if self.fail:
            raise RuntimeError("table down")
        return self.rows.get(key)

    def put(self, key, expires_at, caller):
        if self.fail:
            raise RuntimeError("table down")
        self.puts.append(key)
        self.rows[key] = (expires_at, caller)


def test_a_proof_another_container_verified_needs_no_sts_call():
    shared = FakeShared()
    _verifier(FakeSts(), shared=shared).verify(_url())
    sts = FakeSts()
    caller = _verifier(sts, shared=shared).verify(_url())
    assert caller.role_name == "m2-dev-agents-runtime-role" and sts.calls == []


def test_the_shared_cache_stores_only_a_hash_of_the_proof():
    shared = FakeShared()
    _verifier(FakeSts(), shared=shared).verify(_url())
    (key,) = shared.puts
    assert len(key) == 64 and "sts." not in key


def test_an_expired_shared_entry_is_ignored():
    import hashlib

    from shared_utilities.caller_proof import ProvenCaller

    key = hashlib.sha256(_url().encode()).hexdigest()
    old = ProvenCaller(account=ACCOUNT, role_name="stale-role", arn="x")
    sts = FakeSts()
    caller = _verifier(sts, shared=FakeShared({key: (NOW - 1, old)})).verify(_url())
    assert caller.role_name == "m2-dev-agents-runtime-role" and len(sts.calls) == 1


def test_a_shared_cache_fault_falls_back_to_sts():
    sts = FakeSts()
    caller = _verifier(sts, shared=FakeShared(fail=True)).verify(_url())
    assert caller.role_name == "m2-dev-agents-runtime-role" and len(sts.calls) == 1


def test_a_rejected_proof_is_never_shared():
    shared = FakeShared()
    with pytest.raises(ProofRejectedError):
        _verifier(FakeSts((403, None)), shared=shared).verify(_url())
    assert shared.puts == []


def test_the_shape_is_checked_before_the_shared_cache():
    shared = FakeShared()
    with pytest.raises(ProofRejectedError):
        _verifier(FakeSts(), shared=shared).verify(_url(_host="evil.example.com"))
    assert shared.puts == []


def test_the_sts_fetch_reuses_one_connection_pool(monkeypatch):
    from shared_utilities import caller_proof

    made = []

    class Pool:
        def __init__(self, **kw):
            made.append(kw)

        def request(self, method, url, headers, timeout, retries):
            return type(
                "R", (), {"status": 200, "data": b"<Arn>arn:aws:sts::1:assumed-role/r/s</Arn>"}
            )()

    monkeypatch.setattr(caller_proof, "_POOL", None)
    monkeypatch.setattr("urllib3.PoolManager", Pool)
    for _ in range(3):
        assert caller_proof._sts_fetch("https://sts.us-east-1.amazonaws.com/?x", {}) == (
            200,
            "arn:aws:sts::1:assumed-role/r/s",
        )
    assert len(made) == 1


def test_the_verifier_reports_where_each_proof_came_from():
    shared = FakeShared()
    first = _verifier(FakeSts(), shared=shared)
    assert first.verify_with_source(_url())[1] == "sts"
    assert first.verify_with_source(_url())[1] == "memory"
    assert _verifier(FakeSts(), shared=shared).verify_with_source(_url())[1] == "shared"


def test_proof_headers_can_use_the_callers_own_credentials(monkeypatch):
    from shared_utilities import caller_proof

    class Creds:
        access_key = "AKIANODEROLE"
        secret_key = "s"
        token = "t"

    monkeypatch.setattr(caller_proof, "_SOURCES", {})
    monkeypatch.setattr(
        caller_proof, "_frozen_credentials", lambda: pytest.fail("default creds used")
    )
    url = "https://abc123.execute-api.us-east-1.amazonaws.com/v1/assets/a1"
    first = caller_proof.proof_headers(url, credentials=Creds())[caller_proof.PROOF_HEADER]
    again = caller_proof.proof_headers(url, credentials=Creds())[caller_proof.PROOF_HEADER]
    assert "AKIANODEROLE" in first and first == again


class _Creds:
    access_key = "AKIASERVICEROLE"
    secret_key = "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY"
    token = "t"


def test_add_caller_proof_puts_the_proof_on_the_request_before_signing(monkeypatch):
    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest
    from shared_utilities import caller_proof

    monkeypatch.setattr(caller_proof, "_SOURCES", {})
    req = AWSRequest(
        method="GET", url="https://abc123.execute-api.us-east-1.amazonaws.com/v1/assets/a1"
    )
    caller_proof.add_caller_proof(req, _Creds())
    SigV4Auth(_Creds(), "execute-api", "us-east-1").add_auth(req)
    assert "AKIASERVICEROLE" in req.headers[caller_proof.PROOF_HEADER]
    signed = req.headers["Authorization"].split("SignedHeaders=")[1].split(",")[0]
    assert "x-ml-caller-proof" in signed.split(";")


def test_add_caller_proof_leaves_other_hosts_alone(monkeypatch):
    from botocore.awsrequest import AWSRequest
    from shared_utilities import caller_proof

    req = AWSRequest(method="GET", url="https://search-domain.us-east-1.es.amazonaws.com/_search")
    caller_proof.add_caller_proof(req, _Creds())
    assert caller_proof.PROOF_HEADER not in req.headers


def test_add_caller_proof_never_fails_the_call(monkeypatch):
    from botocore.awsrequest import AWSRequest
    from shared_utilities import caller_proof

    def broken(*_a, **_k):
        raise RuntimeError("no clock")

    monkeypatch.setattr(caller_proof, "proof_headers", broken)
    req = AWSRequest(method="GET", url="https://abc123.execute-api.us-east-1.amazonaws.com/v1/x")
    caller_proof.add_caller_proof(req, _Creds())
    assert caller_proof.PROOF_HEADER not in req.headers


def test_add_caller_proof_accepts_unfrozen_credentials(monkeypatch):
    from botocore.awsrequest import AWSRequest
    from shared_utilities import caller_proof

    class Session:
        def get_frozen_credentials(self):
            return _Creds()

    monkeypatch.setattr(caller_proof, "_SOURCES", {})
    req = AWSRequest(method="GET", url="https://abc123.execute-api.us-east-1.amazonaws.com/v1/x")
    caller_proof.add_caller_proof(req, Session())
    assert "AKIASERVICEROLE" in req.headers[caller_proof.PROOF_HEADER]
