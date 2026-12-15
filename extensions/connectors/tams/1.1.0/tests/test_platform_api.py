"""Signed platform calls, credential resolution and asset registration."""

from __future__ import annotations

import io
import json
import urllib.error
from typing import Any

import pytest
from botocore.credentials import Credentials
from identity_proof import IDENTITY_PROOF_HEADER, clear_identity_proof_cache
from platform_api import Platform, PlatformError

from tests._store import SOURCE

BASE = "https://api.example.test/v1"
SECRET = {
    "endpoint": "https://tams.example.test/8.1/",
    "tokenUrl": "https://auth.example.test/oauth2/token",
    "clientId": "client-id",
    "clientSecret": "client-secret-value",
    "scopes": "tams-api/read, tams-api/write",
}


class Response:
    def __init__(self, status: int, payload: Any) -> None:
        self.status = status
        self._raw = json.dumps(payload).encode()

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Opener:
    def __init__(self, *answers: tuple[int, Any]) -> None:
        self.answers = list(answers)
        self.requests: list[Any] = []

    def __call__(self, request, timeout):
        self.requests.append(request)
        status, payload = self.answers.pop(0)
        if status >= 400:
            raise urllib.error.HTTPError(
                request.full_url, status, "error", {}, io.BytesIO(json.dumps(payload).encode())
            )
        return Response(status, payload)


class Secrets:
    def __init__(self, secret: dict) -> None:
        self.secret = secret
        self.calls: list[dict] = []

    def get_secret_value(self, **kwargs):
        self.calls.append(kwargs)
        return {"SecretString": json.dumps(self.secret)}


def _platform(opener: Opener, secrets: Secrets | None = None) -> Platform:
    clear_identity_proof_cache()
    return Platform(
        base_url=BASE + "/",
        tenant_id="t-1",
        connector_id="c-1",
        secrets_client=secrets,
        opener=opener,
        credentials=lambda: Credentials("AKIDEXAMPLE", "secret").get_frozen_credentials(),
        region="us-east-1",
    )


def _header(request, name: str) -> str | None:
    return {k.lower(): v for k, v in request.header_items()}.get(name.lower())


def test_every_call_carries_the_signed_identity_and_sigv4():
    opener = Opener((200, {"data": {"assetId": "asset-1"}}))

    _platform(opener).register_source_asset(
        source_id="aedfa17e-0000-4000-8000-000000000001",
        endpoint="https://tams.example.test/8.1",
        flow_id="087bd52b-0000-4000-8000-000000000002",
        title="Example News",
        media_type="video",
    )

    (request,) = opener.requests
    assert request.full_url == f"{BASE}/assets"
    assert request.get_method() == "POST"
    assert _header(request, "X-Tenant-ID") == "t-1"
    assert _header(request, "X-Source-Service") == "connector-worker"
    proof = _header(request, IDENTITY_PROOF_HEADER)
    assert proof and "Action=GetCallerIdentity" in proof and "X-Amz-Signature=" in proof
    authorization = _header(request, "Authorization")
    assert authorization.startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/")
    assert "/execute-api/aws4_request" in authorization
    assert "x-ml-identity-proof" in authorization  # the proof is inside the signature
    assert json.loads(request.data)["storageLocation"]["locator"]["flowId"] == (
        "087bd52b-0000-4000-8000-000000000002"
    )


def test_the_integration_resolves_to_an_in_memory_client_config():
    opener = Opener(
        (
            200,
            {
                "data": {
                    "integrationId": "int-1",
                    "secretArn": "arn:aws:secretsmanager:us-east-1:1:secret:tams",
                    "status": "active",
                    "provider": "tams",
                    "versionStage": "AWSCURRENT",
                }
            },
        )
    )
    secrets = Secrets(SECRET)

    config = _platform(opener, secrets).tams_config("int-1")

    assert opener.requests[0].full_url == f"{BASE}/integrations/int-1/resolve"
    assert opener.requests[0].get_method() == "POST"
    assert secrets.calls == [
        {"SecretId": "arn:aws:secretsmanager:us-east-1:1:secret:tams", "VersionStage": "AWSCURRENT"}
    ]
    assert config.endpoint == "https://tams.example.test/8.1"
    assert config.scope == "tams-api/read tams-api/write"
    assert config.client_id == "client-id"
    assert "client-secret-value" not in repr(config)


def test_an_integration_of_another_provider_is_refused():
    opener = Opener((200, {"data": {"secretArn": "arn", "provider": "openai"}}))

    with pytest.raises(PlatformError, match="not a TAMS integration"):
        _platform(opener, Secrets(SECRET)).tams_config("int-1")


def test_incomplete_credentials_never_echo_the_secret():
    opener = Opener((200, {"data": {"secretArn": "arn", "provider": "tams"}}))
    secret = {k: v for k, v in SECRET.items() if k != "tokenUrl"}

    with pytest.raises(PlatformError) as caught:
        _platform(opener, Secrets(secret)).tams_config("int-1")

    assert "client-secret-value" not in str(caught.value)


def test_a_refused_resolution_names_its_status_and_code():
    opener = Opener((404, {"error": {"code": "INTEGRATION_NOT_FOUND", "message": "missing"}}))

    with pytest.raises(PlatformError) as caught:
        _platform(opener).tams_config("int-1")

    assert (caught.value.status, caught.value.code) == (404, "INTEGRATION_NOT_FOUND")


def test_registration_posts_the_tams_location():
    opener = Opener((201, {"data": {"assetId": "asset-9", "decision": "new_asset"}}))

    asset_id = _platform(opener).register_source_asset(
        source_id=SOURCE,
        endpoint="https://tams.example.test/8.1",
        flow_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        title="Example News",
        media_type="video",
        media_format="mpegts",
    )

    assert asset_id == "asset-9"
    body = json.loads(opener.requests[0].data)
    assert body == {
        "source": "connector",
        "connectorId": "c-1",
        "title": "Example News",
        "storageLocation": {
            "provider": "source",
            "uri": f"source://tams.example.test/{SOURCE}",
            "locator": {
                "sourceRef": SOURCE,
                "endpoint": "https://tams.example.test/8.1",
                "flowId": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            },
        },
        "classification": {"mediaType": "video", "format": "mpegts"},
    }


def test_a_repeat_registration_without_an_id_falls_back_to_by_location():
    opener = Opener((200, {"data": {"decision": "no_op"}}), (200, {"data": {"assetId": "asset-1"}}))

    asset_id = _platform(opener).register_source_asset(
        source_id=SOURCE,
        endpoint="https://tams.example.test/8.1",
        flow_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        title="x",
        media_type="audio",
    )

    assert asset_id == "asset-1"
    assert opener.requests[1].get_method() == "GET"
    assert opener.requests[1].full_url == (
        f"{BASE}/assets/by-location?provider=source"
        f"&storageUri=source%3A%2F%2Ftams.example.test%2F{SOURCE}"
    )


def test_an_unreachable_platform_is_a_platform_error():
    def unreachable(request, timeout):
        raise urllib.error.URLError("dns")

    platform = Platform(
        base_url=BASE,
        tenant_id="t-1",
        connector_id="c-1",
        opener=unreachable,
        credentials=lambda: Credentials("AKIDEXAMPLE", "secret").get_frozen_credentials(),
    )

    with pytest.raises(PlatformError) as caught:
        platform.tams_config("int-1")

    assert caught.value.status == 0
