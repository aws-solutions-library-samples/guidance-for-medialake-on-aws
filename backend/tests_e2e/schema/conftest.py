"""Schema Service E2E acceptance harness (the verification bar).

Runs against a REAL deployed environment. Opt-in and environment-driven — never
collected in the unit run (the parent :mod:`tests_e2e.conftest` skips everything
unless ``ML_E2E=1``).

Required environment:
    ML_E2E=1                       enable the suite
    ML_E2E_API_URL                 e.g. https://<api-id>.execute-api.<region>.amazonaws.com/v1
    ML_E2E_COGNITO_CLIENT_ID       Cognito app client (USER_PASSWORD_AUTH enabled)
    ML_E2E_USERNAME / ML_E2E_PASSWORD
    AWS_PROFILE / ML_E2E_REGION    credentials and Region for Cognito (boto3)

Deliberately independent of the connector harness: the schema suite needs no S3
bucket and no connector, so it overrides the parent's ``api`` fixture rather
than inheriting its (connector-specific) required-env list.

Design notes:
    * The client surfaces RESPONSE HEADERS (``last_headers``) — the schema
      contract is header-bearing (ETag / If-None-Match / If-Match / Cache-Control)
      and those are load-bearing assertions, not decoration.
    * Every authored artifact is namespaced by a unique per-run token so runs
      never collide and a failed run stays inspectable in the environment.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from typing import Any

import pytest

#: The only version a freshly created schema has. Schemas start at 1.0.0 — there is
#: no 0.x phase, because `draft`/`published`/`superseded` already carry "not yet a
#: contract" (the Schema service's ``domain/lifecycle.py`` owns ``FIRST_MAJOR``).
INITIAL_SCHEMA_VERSION = "1.0.0"

pytestmark = pytest.mark.e2e


# ---------------------------------------------------------------------------
# API client
# ---------------------------------------------------------------------------


@dataclass
class ApiClient:
    """Thin JWT-authenticated JSON client that also exposes response headers."""

    base_url: str
    token: str
    default_timeout: int = 60
    last_status: int = field(default=0, init=False)
    last_headers: dict[str, str] = field(default_factory=dict, init=False)

    def request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        *,
        headers: dict[str, str] | None = None,
        expected: tuple[int, ...] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.base_url}/{path.lstrip('/')}"
        data = json.dumps(body).encode() if body is not None else None
        req_headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }
        req_headers.update(headers or {})
        req = urllib.request.Request(url, data=data, method=method, headers=req_headers)
        try:
            resp = urllib.request.urlopen(req, timeout=self.default_timeout)  # noqa: S310
            self.last_status = resp.status
            self.last_headers = {k.lower(): v for k, v in resp.headers.items()}
            raw = resp.read()
        except urllib.error.HTTPError as e:
            self.last_status = e.code
            self.last_headers = {k.lower(): v for k, v in (e.headers or {}).items()}
            raw = e.read()
        payload: dict[str, Any] = {}
        if raw:
            try:
                payload = json.loads(raw.decode())
            except json.JSONDecodeError:
                payload = {"_raw": raw.decode(errors="replace")[:400]}
        if expected is not None and self.last_status not in expected:
            raise AssertionError(
                f"{method} {path} -> {self.last_status} (expected {expected}): "
                f"{json.dumps(payload)[:600]}"
            )
        return payload

    # ---- verbs ------------------------------------------------------------
    def get(self, path: str, **kw) -> dict[str, Any]:
        return self.request("GET", path, **kw)

    def post(self, path: str, body: dict | None = None, **kw) -> dict[str, Any]:
        return self.request("POST", path, body or {}, **kw)

    def patch(self, path: str, body: dict, **kw) -> dict[str, Any]:
        return self.request("PATCH", path, body, **kw)

    def delete(self, path: str, **kw) -> dict[str, Any]:
        return self.request("DELETE", path, **kw)

    def data(self, path: str, **kw) -> Any:
        return self.get(path, **kw).get("data")

    def etag(self) -> str:
        return self.last_headers.get("etag", "")


def wait_for(probe, *, timeout: float = 180.0, interval: float = 5.0, desc: str = "condition"):
    """Poll ``probe`` until truthy; fail with the last observed value on timeout."""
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
def schema_env() -> dict[str, str]:
    required = [
        "ML_E2E_API_URL",
        "ML_E2E_COGNITO_CLIENT_ID",
        "ML_E2E_USERNAME",
        "ML_E2E_PASSWORD",
    ]
    missing = [k for k in required if not os.environ.get(k)]
    if missing:
        pytest.skip(f"Schema E2E env incomplete: missing {missing}")
    return {k: os.environ[k] for k in required}


@pytest.fixture(scope="session")
def api(schema_env) -> ApiClient:
    """Authenticated client for the deployed REST API (overrides the parent fixture)."""
    import boto3

    from tests_e2e.conftest import e2e_region

    cognito = boto3.client("cognito-idp", region_name=e2e_region())
    resp = cognito.initiate_auth(
        AuthFlow="USER_PASSWORD_AUTH",
        ClientId=schema_env["ML_E2E_COGNITO_CLIENT_ID"],
        AuthParameters={
            "USERNAME": schema_env["ML_E2E_USERNAME"],
            "PASSWORD": schema_env["ML_E2E_PASSWORD"],
        },
    )
    token = resp["AuthenticationResult"]["AccessToken"]
    return ApiClient(base_url=schema_env["ML_E2E_API_URL"].rstrip("/"), token=token)


@pytest.fixture(scope="session")
def run_token() -> str:
    """Unique per-run token mixed into every authored schema/namespace name."""
    return uuid.uuid4().hex[:8]


@pytest.fixture(scope="session")
def helpers(api, run_token) -> SchemaE2EHelpers:
    return SchemaE2EHelpers(api, run_token)


class SchemaE2EHelpers:
    """Shared schema-service operations: catalog reads, authoring, publishing."""

    def __init__(self, api: ApiClient, run_token: str):
        self.api = api
        self.run_token = run_token
        self.wait_for = wait_for

    # ---- catalog / discovery --------------------------------------------
    def list_typed(self, typed: str, *, status: str = "active", page_size: int = 100) -> list[dict]:
        """All items of a typed sub-collection, following cursors."""
        items: list[dict] = []
        cursor: str | None = None
        while True:
            path = f"schemas/{typed}?status={status}&pageSize={page_size}"
            if cursor:
                path += f"&cursor={urllib.parse.quote(cursor, safe='')}"
            payload = self.api.get(path, expected=(200,))
            data = payload.get("data") or {}
            items.extend(data.get("items") or [])
            cursor = (data.get("pagination") or {}).get("nextCursor")
            if not cursor:
                return items

    def names(self, typed: str) -> set[str]:
        return {i.get("name") for i in self.list_typed(typed)}

    def system_names(self, typed: str) -> set[str]:
        return {i.get("name") for i in self.list_typed(typed) if i.get("origin") == "system"}

    # ---- capabilities ---------------------------------------------------
    def capabilities(self, *, effective: bool = False, if_none_match: str | None = None) -> dict:
        path = "schemas/capabilities" + ("?effective=true" if effective else "")
        headers = {"If-None-Match": if_none_match} if if_none_match else None
        return self.api.get(path, headers=headers, expected=(200, 304))

    # ---- authoring ------------------------------------------------------
    def create_schema(self, typed: str, body: dict) -> dict:
        return self.api.post(f"schemas/{typed}", body, expected=(201,)).get("data") or {}

    def publish(self, typed: str, schema_id: str, version: str = INITIAL_SCHEMA_VERSION) -> dict:
        """Publish a draft version (the endpoint takes an empty body).

        Defaults to a freshly created schema's only version, so call sites do not
        each hardcode a constant that belongs to the Schema service.
        """
        return (
            self.api.post(
                f"schemas/{typed}/{schema_id}/versions/{version}/publish",
                {},
                expected=(200,),
            ).get("data")
            or {}
        )

    def new_draft(self, typed: str, schema_id: str, body: dict) -> dict:
        return (
            self.api.post(f"schemas/{typed}/{schema_id}/versions", body, expected=(201,)).get(
                "data"
            )
            or {}
        )

    def get_schema(self, typed: str, schema_id: str, query: str = "") -> dict:
        return (
            self.api.get(f"schemas/{typed}/{schema_id}{query}", expected=(200,)).get("data") or {}
        )
