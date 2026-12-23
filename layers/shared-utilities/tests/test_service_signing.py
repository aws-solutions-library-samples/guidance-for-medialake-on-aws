"""``sign_platform_request`` — the one way a platform service signs a platform call.

Two properties carry the weight:

* the identity proof is attached BEFORE SigV4, so it sits inside ``SignedHeaders``
  with the identity headers (``X-Source-Service``, ``X-Tenant-ID``) — an intermediary
  cannot swap one caller's proof onto another request without breaking the signature
  if a method is ever moved to AWS_IAM;
* the proof's audience is the host the request goes to, which is what the authorizer
  verifies it against.
"""

from __future__ import annotations

from urllib.parse import parse_qs

import pytest
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials
from shared_utilities.identity_proof import (
    IDENTITY_PROOF_HEADER,
    clear_identity_proof_cache,
    mint_identity_proof,
)
from shared_utilities.service_signing import (
    execute_api_region,
    sign_platform_request,
    signed_platform_headers,
)

HOST = "abc123.execute-api.eu-west-1.amazonaws.com"
URL = f"https://{HOST}/v1/pipelines/callbacks/cb-x/complete"
CREDS = Credentials("AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "SESSION")


@pytest.fixture(autouse=True)
def _fresh_cache():
    clear_identity_proof_cache()
    yield
    clear_identity_proof_cache()


def _signed_headers(authorization: str) -> list[str]:
    part = next(p for p in authorization.split(", ") if p.startswith("SignedHeaders="))
    return part.removeprefix("SignedHeaders=").split(";")


def _credential_region(authorization: str) -> str:
    part = next(p for p in authorization.split(", ") if "Credential=" in p)
    return part.split("Credential=")[1].split("/")[2]


class TestSignPlatformRequest:
    def _request(self, **headers) -> AWSRequest:
        return AWSRequest(
            method="POST",
            url=URL,
            data=b'{"status":"succeeded"}',
            headers={"X-Source-Service": "reviews-service", "X-Tenant-ID": "t-1", **headers},
        )

    def test_a_proof_the_caller_already_set_is_replaced_not_doubled(self):
        """Found live: the rates lookup set the caller proof, then the signer added one.

        botocore's headers add on assignment, so the request held two. SigV4 signs
        every value of a header, the HTTP client sends one (``dict`` keeps one), and
        API Gateway answered 403 INVALID_SIGNATURE. The model then had no price and
        every chat run stopped for a cost approval.
        """
        from shared_utilities.caller_proof import PROOF_HEADER, proof_headers

        request = self._request(
            **proof_headers(URL, credentials=CREDS), **{IDENTITY_PROOF_HEADER: "stale"}
        )
        sign_platform_request(request, credentials=CREDS)
        assert len(request.headers.get_all(PROOF_HEADER)) == 1
        assert len(request.headers.get_all(IDENTITY_PROOF_HEADER)) == 1
        assert request.headers[IDENTITY_PROOF_HEADER] != "stale"

    def test_the_proof_is_inside_the_signature(self):
        request = sign_platform_request(self._request(), credentials=CREDS)
        signed = _signed_headers(request.headers["Authorization"])
        assert IDENTITY_PROOF_HEADER.lower() in signed
        assert "x-source-service" in signed
        assert "x-tenant-id" in signed

    def test_the_proof_is_for_the_target_host(self, monkeypatch):
        monkeypatch.setenv("AWS_REGION", "eu-west-1")
        request = sign_platform_request(self._request(), credentials=CREDS)
        expected = mint_identity_proof(audience=HOST, credentials=CREDS, region="eu-west-1")
        assert request.headers[IDENTITY_PROOF_HEADER] == expected

    def test_the_proof_is_a_get_caller_identity_presign(self):
        request = sign_platform_request(self._request(), credentials=CREDS)
        params = parse_qs(request.headers[IDENTITY_PROOF_HEADER])
        assert params["Action"] == ["GetCallerIdentity"]

    def test_execute_api_is_signed_for_the_region_in_the_host(self, monkeypatch):
        """A satellite in another region calls the primary API; the execute-api signature
        must name the API's region, not the caller's."""
        monkeypatch.setenv("AWS_REGION", "us-east-1")
        request = sign_platform_request(self._request(), credentials=CREDS)
        assert _credential_region(request.headers["Authorization"]) == "eu-west-1"

    def test_an_explicit_region_wins(self):
        request = sign_platform_request(self._request(), credentials=CREDS, region="ap-south-1")
        assert _credential_region(request.headers["Authorization"]) == "ap-south-1"

    def test_it_signs_in_place_and_returns_the_request(self):
        request = self._request()
        assert sign_platform_request(request, credentials=CREDS) is request


class TestExecuteApiRegion:
    def test_the_host_region_is_used(self):
        assert execute_api_region(URL) == "eu-west-1"

    def test_a_custom_domain_falls_back(self, monkeypatch):
        monkeypatch.setenv("AWS_REGION", "ca-central-1")
        assert execute_api_region("https://api.example.com/v1/x") == "ca-central-1"
        assert execute_api_region("https://api.example.com/v1/x", "sa-east-1") == "sa-east-1"


class TestSignedPlatformHeaders:
    def test_it_returns_the_full_header_set(self):
        headers = signed_platform_headers(
            "get", URL, headers={"X-Source-Service": "nodes-api"}, credentials=CREDS
        )
        assert headers["X-Source-Service"] == "nodes-api"
        assert IDENTITY_PROOF_HEADER in headers
        assert headers["Authorization"].startswith("AWS4-HMAC-SHA256 ")
        assert "X-Amz-Date" in headers
        assert headers["X-Amz-Security-Token"] == "SESSION"
