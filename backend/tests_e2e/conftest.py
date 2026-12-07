"""Connector Service E2E acceptance harness (release gate).

Runs against a REAL deployed environment. Opt-in and environment-driven — never collected
in the unit run (skipped unless ``ML_E2E=1``).

Required environment:
    ML_E2E=1                       enable the suite
    ML_E2E_API_URL                 e.g. https://<cloudfront-domain>/v1
    ML_E2E_COGNITO_CLIENT_ID       Cognito app client (USER_PASSWORD_AUTH enabled)
    ML_E2E_USERNAME / ML_E2E_PASSWORD
    ML_E2E_BUCKET                  versioning-enabled S3 bucket the connector watches
    ML_E2E_CONNECTOR_ID            the deployed connector under test, created with
                                   storage prefix ``media/`` (test_11_3 adds a second
                                   connector on ``media2/``; overlapping storage is refused)
    AWS_PROFILE                    credentials for S3 + Cognito (boto3)
    ML_E2E_REGION                  the stack's Region (default us-east-1). Not AWS_REGION:
                                   backend/conftest.py pins AWS_REGION to us-east-1 for
                                   every pytest session, so an exported one is overwritten

Design notes:
    * Every run works under a UNIQUE key prefix (``media/e2e-{run}/``) so runs never
      interfere and the bucket stays inspectable after a failure.
    * Event-driven paths are asserted by POLLING the public API (registration status /
      duplicate-review / DLQ) — never by scraping logs — so the suite validates exactly
      what an operator sees.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from typing import Any

import pytest

pytestmark = pytest.mark.e2e


def _enabled() -> bool:
    return os.environ.get("ML_E2E") == "1"


def e2e_region() -> str:
    """The deployed stack's Region; every boto3 client in the suite is pinned to it."""
    return os.environ.get("ML_E2E_REGION") or "us-east-1"


def pytest_collection_modifyitems(config, items):  # noqa: ARG001
    if _enabled():
        return
    skip = pytest.mark.skip(reason="E2E suite is opt-in: set ML_E2E=1 + env config")
    for item in items:
        item.add_marker(skip)


# ---------------------------------------------------------------------------
# API client
# ---------------------------------------------------------------------------


@dataclass
class ApiClient:
    """Thin JWT-authenticated JSON client over the deployed REST API."""

    base_url: str
    token: str
    default_timeout: int = 60
    last_status: int = field(default=0, init=False)

    def request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        *,
        expected: tuple[int, ...] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.base_url}/{path.lstrip('/')}"
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
        )
        try:
            resp = urllib.request.urlopen(req, timeout=self.default_timeout)  # noqa: S310
            self.last_status = resp.status
            raw = resp.read()
        except urllib.error.HTTPError as e:
            self.last_status = e.code
            raw = e.read()
        payload = json.loads(raw.decode()) if raw else {}
        if expected is not None and self.last_status not in expected:
            raise AssertionError(
                f"{method} {path} -> {self.last_status} (expected {expected}): "
                f"{json.dumps(payload)[:400]}"
            )
        return payload

    def get(self, path: str, **kw) -> dict[str, Any]:
        return self.request("GET", path, **kw)

    def post(self, path: str, body: dict | None = None, **kw) -> dict[str, Any]:
        return self.request("POST", path, body or {}, **kw)

    def patch(self, path: str, body: dict, **kw) -> dict[str, Any]:
        return self.request("PATCH", path, body, **kw)

    def data(self, path: str, **kw) -> Any:
        return self.get(path, **kw).get("data")


def wait_for(
    probe,
    *,
    timeout: float = 180.0,
    interval: float = 5.0,
    desc: str = "condition",
):
    """Poll ``probe`` until it returns a truthy value; fail with the last value on timeout."""
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = probe()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"Timed out ({timeout}s) waiting for {desc}; last={last!r}")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def e2e_env() -> dict[str, str]:
    required = [
        "ML_E2E_API_URL",
        "ML_E2E_COGNITO_CLIENT_ID",
        "ML_E2E_USERNAME",
        "ML_E2E_PASSWORD",
        "ML_E2E_BUCKET",
        "ML_E2E_CONNECTOR_ID",
    ]
    missing = [k for k in required if not os.environ.get(k)]
    if missing:
        pytest.skip(f"E2E env incomplete: missing {missing}")
    return {k: os.environ[k] for k in required}


@pytest.fixture(scope="session")
def api(e2e_env) -> ApiClient:
    import boto3

    cognito = boto3.client("cognito-idp", region_name=e2e_region())
    resp = cognito.initiate_auth(
        AuthFlow="USER_PASSWORD_AUTH",
        ClientId=e2e_env["ML_E2E_COGNITO_CLIENT_ID"],
        AuthParameters={
            "USERNAME": e2e_env["ML_E2E_USERNAME"],
            "PASSWORD": e2e_env["ML_E2E_PASSWORD"],
        },
    )
    token = resp["AuthenticationResult"]["AccessToken"]
    return ApiClient(base_url=e2e_env["ML_E2E_API_URL"].rstrip("/"), token=token)


@pytest.fixture(scope="session")
def s3(e2e_env):  # noqa: ARG001
    import boto3

    return boto3.client("s3", region_name=e2e_region())


@pytest.fixture(scope="session")
def bucket(e2e_env) -> str:
    return e2e_env["ML_E2E_BUCKET"]


@pytest.fixture(scope="session")
def connector_id(e2e_env) -> str:
    return e2e_env["ML_E2E_CONNECTOR_ID"]


@pytest.fixture(scope="session")
def run_prefix() -> str:
    """Unique per-run key prefix under the connector's allowed scope."""
    return f"media/e2e-{uuid.uuid4().hex[:8]}"


@pytest.fixture(scope="session")
def helpers(api, s3, bucket, connector_id, run_prefix):
    return E2EHelpers(api, s3, bucket, connector_id, run_prefix)


class E2EHelpers:
    """Shared cross-story operations: upload, status polling, dedup config, candidates."""

    def __init__(self, api: ApiClient, s3, bucket: str, connector_id: str, run_prefix: str):
        self.api = api
        self.s3 = s3
        self.bucket = bucket
        self.connector_id = connector_id
        self.run_prefix = run_prefix
        self.wait_for = wait_for  # re-exported so tests never import conftest directly

    # ---- content ---------------------------------------------------------
    def unique_png(self, salt: str) -> bytes:
        """A structurally valid PNG whose bytes (and CRC) are unique per salt AND per run.

        The run prefix is mixed into the pixel data so a salt reused across runs never
        collides with a prior run's content (dedup would quarantine it instead of
        minting, poisoning every downstream assertion).
        """
        salt = f"{self.run_prefix}:{salt}"
        import struct
        import zlib

        def chunk(t: bytes, d: bytes) -> bytes:
            c = t + d
            return struct.pack(">I", len(d)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)

        import hashlib

        ihdr = struct.pack(">IIBBBBB", 8, 8, 8, 2, 0, 0, 0)
        # Hash-derived pixel row: distinct for ANY distinct salt (plain truncation
        # collided for salts sharing a 24-byte prefix, e.g. "golden" vs "golden-v2").
        row = hashlib.sha256(salt.encode()).digest()[:24]
        raw = b"".join(b"\x00" + row for _ in range(8))
        return (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw))
            + chunk(b"IEND", b"")
        )

    def upload(self, key: str, body: bytes) -> str:
        """Upload under the run prefix; returns the full key.

        ``ChecksumAlgorithm=CRC64NVME`` requests the NATIVE S3 checksum (what the AWS
        CLI and modern SDKs compute by default). boto3's bare ``put_object`` defaults to
        CRC32, which leaves the object without a CRC64NVME → the Worker ingests it
        hashless and dedup never fires at registration (the async compute attaches the
        digest later, but the decision rule does not retroactively dedup — a documented
        deferred gap).
        """
        full_key = f"{self.run_prefix}/{key}"
        self.s3.put_object(
            Bucket=self.bucket, Key=full_key, Body=body, ChecksumAlgorithm="CRC64NVME"
        )
        return full_key

    def uri(self, full_key: str) -> str:
        return f"s3://{self.bucket}/{full_key}"

    # ---- API projections -------------------------------------------------
    def registration(self, full_key: str) -> dict:
        from urllib.parse import quote

        return self.api.data(
            f"connectors/{self.connector_id}/explorer/registration"
            f"?storageUri={quote(self.uri(full_key), safe='')}"
        )

    def wait_registration(self, full_key: str, statuses: set[str], timeout: float = 240.0) -> dict:
        return wait_for(
            lambda: (
                r if (r := self.registration(full_key)) and r.get("status") in statuses else None
            ),
            timeout=timeout,
            interval=6.0,
            desc=f"registration of {full_key} in {statuses}",
        )

    def trace(self, full_key: str) -> dict:
        from urllib.parse import quote

        return self.api.data(
            f"connectors/{self.connector_id}/debug/trace"
            f"?storageUri={quote(self.uri(full_key), safe='')}"
        )

    def pending_candidates(self) -> list[dict]:
        data = self.api.data("assets/duplicate-review") or {}
        return data.get("items", [])

    def candidate_for(self, full_key: str) -> dict | None:
        target = self.uri(full_key)
        for c in self.pending_candidates():
            if c.get("candidateUri") == target:
                return c
        return None

    def set_dedup_strategy(self, strategy: str) -> None:
        """PATCH the connector's dedup strategy and wait for the Worker env to settle."""
        self.api.patch(
            f"connectors/{self.connector_id}",
            {"deduplicationConfig": {"strategy": strategy}},
            expected=(200,),
        )
        # The runtime config push triggers a Lambda config update; give it time to
        # reach Active before the next ingest (function updates settle in seconds).
        time.sleep(12)

    def asset(self, asset_id: str) -> dict:
        return self.api.data(f"assets/{asset_id}")
