"""The STS identity-proof verifier (signed service identity).

Round trip with the REAL minting code: the shared layer's
``shared_utilities/identity_proof.py`` (loaded by path — it depends on botocore
only) presigns with fake credentials, and the verifier is checked to rebuild
exactly the STS request that signature covers — host from the proof's own
credential scope, the audience header supplied by the authorizer. STS itself is
a fake ``fetch``.
"""

from __future__ import annotations

import importlib.util
import json
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

import pytest
from botocore.credentials import Credentials

from identity_proof import (
    AUDIENCE_HEADER,
    IdentityProofUnavailableError,
    IdentityProofVerifier,
    caller_from_arn,
)
from models import InvalidSignatureError

_REPO = Path(__file__).resolve().parents[5]
_spec = importlib.util.spec_from_file_location(
    "_shared_identity_proof",
    _REPO / "layers/shared-utilities/python/shared_utilities/identity_proof.py",
)
minting = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(minting)

ACCOUNT = "123456789012"
ARN = f"arn:aws:sts::{ACCOUNT}:assumed-role/ml2-dev-ReviewsStack-ApiRole-XYZ/ml2-dev-reviews-api"
AUDIENCE = "abc123.execute-api.us-east-1.amazonaws.com"
CREDS = Credentials("AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "tok")


def _sts_ok(arn: str = ARN, account: str = ACCOUNT) -> bytes:
    return json.dumps(
        {
            "GetCallerIdentityResponse": {
                "GetCallerIdentityResult": {"Arn": arn, "Account": account, "UserId": "AROA:x"}
            }
        }
    ).encode()


class _Fetch:
    def __init__(self, *responses):
        self.responses = list(responses) or [(200, _sts_ok())]
        self.calls: list[tuple[str, dict[str, str]]] = []

    def __call__(self, url, headers, timeout):
        self.calls.append((url, dict(headers)))
        response = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(response, Exception):
            raise response
        return response


@pytest.fixture(autouse=True)
def _fresh_cache():
    minting.clear_identity_proof_cache()
    yield
    minting.clear_identity_proof_cache()


def _proof(region: str = "us-east-1", audience: str = AUDIENCE) -> str:
    return minting.mint_identity_proof(audience=audience, credentials=CREDS, region=region)


class TestRoundTrip:
    def test_the_minted_proof_is_redeemed_at_the_regional_sts_endpoint(self):
        fetch = _Fetch()
        caller = IdentityProofVerifier(fetch=fetch).verify(_proof(), audience=AUDIENCE)
        assert caller.account_id == ACCOUNT
        assert caller.role_name == "ml2-dev-ReviewsStack-ApiRole-XYZ"
        assert caller.session_name == "ml2-dev-reviews-api"
        url, headers = fetch.calls[0]
        assert urlsplit(url).hostname == "sts.us-east-1.amazonaws.com"
        assert headers[AUDIENCE_HEADER] == AUDIENCE
        assert headers["Accept"] == "application/json"

    def test_the_proof_signs_host_and_audience_and_nothing_else(self):
        params = dict(parse_qsl(_proof()))
        assert params["X-Amz-SignedHeaders"] == "host;x-ml-audience"
        assert params["Action"] == "GetCallerIdentity"
        assert params["X-Amz-Expires"] == str(minting.PROOF_TTL_S)
        assert params["X-Amz-Security-Token"] == "tok"

    def test_the_region_comes_from_the_proof_not_the_authorizer(self):
        fetch = _Fetch()
        IdentityProofVerifier(fetch=fetch).verify(_proof(region="eu-west-1"), audience=AUDIENCE)
        assert urlsplit(fetch.calls[0][0]).hostname == "sts.eu-west-1.amazonaws.com"

    def test_a_verified_proof_is_cached_until_it_expires(self):
        fetch = _Fetch()
        verifier = IdentityProofVerifier(fetch=fetch)
        proof = _proof()
        verifier.verify(proof, audience=AUDIENCE)
        verifier.verify(proof, audience=AUDIENCE)
        assert len(fetch.calls) == 1

    def test_the_cache_is_per_audience(self):
        """A proof verified for one host is not reused for another — STS decides."""
        fetch = _Fetch((200, _sts_ok()), (403, b"<Error/>"))
        verifier = IdentityProofVerifier(fetch=fetch)
        proof = _proof()
        verifier.verify(proof, audience=AUDIENCE)
        with pytest.raises(InvalidSignatureError, match="rejected"):
            verifier.verify(proof, audience="other.execute-api.us-east-1.amazonaws.com")

    def test_minting_is_cached_per_credentials_and_audience(self):
        assert _proof() == _proof()
        assert _proof() != _proof(audience="other.example.com")


class TestSTSAnswers:
    def test_sts_rejecting_the_signature_is_refused(self):
        verifier = IdentityProofVerifier(fetch=_Fetch((403, b"<ErrorResponse/>")))
        with pytest.raises(InvalidSignatureError, match="rejected"):
            verifier.verify(_proof(), audience=AUDIENCE)

    def test_an_xml_answer_is_understood(self):
        xml = (
            f"<GetCallerIdentityResponse><GetCallerIdentityResult><Arn>{ARN}</Arn>"
            f"<Account>{ACCOUNT}</Account></GetCallerIdentityResult></GetCallerIdentityResponse>"
        ).encode()
        caller = IdentityProofVerifier(fetch=_Fetch((200, xml))).verify(_proof(), audience=AUDIENCE)
        assert caller.arn == ARN

    def test_an_iam_user_is_not_a_service_identity(self):
        fetch = _Fetch((200, _sts_ok(arn=f"arn:aws:iam::{ACCOUNT}:user/operator")))
        with pytest.raises(InvalidSignatureError, match="assumed-role"):
            IdentityProofVerifier(fetch=fetch).verify(_proof(), audience=AUDIENCE)

    def test_an_account_that_disagrees_with_the_arn_is_refused(self):
        fetch = _Fetch((200, _sts_ok(account="999999999999")))
        with pytest.raises(InvalidSignatureError, match="mismatch"):
            IdentityProofVerifier(fetch=fetch).verify(_proof(), audience=AUDIENCE)

    def test_sts_unreachable_fails_closed_after_one_retry(self):
        fetch = _Fetch(OSError("down"), OSError("down"))
        with pytest.raises(IdentityProofUnavailableError):
            IdentityProofVerifier(fetch=fetch).verify(_proof(), audience=AUDIENCE)
        assert len(fetch.calls) == 2

    def test_a_transient_sts_error_is_retried_once(self):
        fetch = _Fetch((503, b""), (200, _sts_ok()))
        caller = IdentityProofVerifier(fetch=fetch).verify(_proof(), audience=AUDIENCE)
        assert caller.arn == ARN


class TestShape:
    """Every malformed proof is refused locally — no network call is made."""

    def _mutate(self, **changes) -> str:
        params = dict(parse_qsl(_proof()))
        for key, value in changes.items():
            if value is None:
                params.pop(key, None)
            else:
                params[key] = value
        return urlencode(params)

    @pytest.mark.parametrize(
        "changes",
        [
            {"Action": "AssumeRole"},
            {"Version": "2020-01-01"},
            {"X-Amz-Algorithm": "AWS4-HMAC-SHA1"},
            {"X-Amz-SignedHeaders": "host"},
            {"X-Amz-SignedHeaders": "host;x-ml-audience;x-extra"},
            {"X-Amz-Expires": "3600"},
            # Longer than any minter issues: the bearer window stays 300 s.
            {"X-Amz-Expires": "301"},
            {"X-Amz-Expires": "0"},
            {"X-Amz-Signature": "not-hex"},
            {"X-Amz-Credential": "AKIA/20261012/evil.example.com#/sts/aws4_request"},
            {"RoleArn": "arn:aws:iam::1:role/x"},
            {"Action": None},
        ],
    )
    def test_refused_without_calling_sts(self, changes):
        fetch = _Fetch()
        with pytest.raises(InvalidSignatureError):
            IdentityProofVerifier(fetch=fetch).verify(self._mutate(**changes), audience=AUDIENCE)
        assert fetch.calls == []

    def test_an_expired_proof_is_refused(self):
        fetch = _Fetch()
        later = time.time() + minting.PROOF_TTL_S + 5
        with pytest.raises(InvalidSignatureError, match="expired"):
            IdentityProofVerifier(fetch=fetch, clock=lambda: later).verify(
                _proof(), audience=AUDIENCE
            )
        assert fetch.calls == []

    def test_a_proof_from_the_future_is_refused(self):
        earlier = time.time() - 3600
        with pytest.raises(InvalidSignatureError, match="future"):
            IdentityProofVerifier(fetch=_Fetch(), clock=lambda: earlier).verify(
                _proof(), audience=AUDIENCE
            )

    def test_a_missing_proof_is_refused(self):
        with pytest.raises(InvalidSignatureError, match="required"):
            IdentityProofVerifier(fetch=_Fetch()).verify("", audience=AUDIENCE)

    def test_a_missing_audience_is_refused(self):
        with pytest.raises(InvalidSignatureError, match="Host"):
            IdentityProofVerifier(fetch=_Fetch()).verify(_proof(), audience="")


class TestCallerFromArn:
    def test_assumed_role(self):
        caller = caller_from_arn(ARN)
        assert caller.role_arn == f"arn:aws:iam::{ACCOUNT}:role/ml2-dev-ReviewsStack-ApiRole-XYZ"

    @pytest.mark.parametrize(
        "arn",
        [
            f"arn:aws:iam::{ACCOUNT}:root",
            f"arn:aws:sts::{ACCOUNT}:federated-user/bob",
            "not-an-arn",
        ],
    )
    def test_anything_else_is_refused(self, arn):
        with pytest.raises(InvalidSignatureError):
            caller_from_arn(arn)
