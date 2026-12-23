"""Everything the worker says to the platform API, and how it learns its Box token.

Every call carries the signed service identity: ``shared_utilities.service_signing`` adds
the identity proof, the caller proof and the SigV4 signature, exactly as every platform
service signs a call to the Media Lake API. The calls are:

* ``POST /integrations/{id}/resolve``: turns ``integrationId`` into a Secrets Manager
  reference. The secret (the Box access token) is read with the connector's role and held
  in memory only. The integrations service's own refresher keeps the token current, so a
  401 is answered by reading the secret again, never by refreshing here.
* ``GET /assets/by-location``: the asset the connector's ingest function registered for a copy.
* ``PUT /assets/{id}/source-facts``: what only Box knows about the file.
* ``POST /connectors/{id}/sync/{syncId}/report``: a sync's progress, failures and end.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import quote

from shared_utilities.service_signing import signed_platform_headers

SOURCE_SERVICE = "connector-worker"
#: Below API Gateway's 29 s integration limit, so a slow call answers rather than hangs.
TIMEOUT_SECONDS = 15
#: How long a resolved token is reused. Box tokens live an hour and the refresher swaps
#: them before they expire, so a short reuse never serves one for long.
TOKEN_TTL_SECONDS = 300


class PlatformError(RuntimeError):
    """A platform call failed; ``status`` is the HTTP status (0 for no response)."""

    def __init__(self, message: str, *, status: int = 0, code: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


class NotSignedIn(PlatformError):
    """The Box integration holds no access token: nobody has signed in with it."""


class Platform:
    """Signed calls to the platform API on behalf of one connector."""

    def __init__(
        self,
        *,
        base_url: str,
        tenant_id: str,
        connector_id: str,
        secrets_client: Any = None,
        opener: Callable[..., Any] | None = None,
        credentials: Any = None,
        region: str | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.tenant_id = tenant_id
        self.connector_id = connector_id
        self._secrets = secrets_client
        self._open = opener or urllib.request.urlopen
        self._credentials = credentials
        self._region = region or os.environ.get("AWS_REGION") or "us-east-1"
        self._clock = clock
        self._tokens: dict[str, tuple[float, str]] = {}

    # ------------------------------------------------------------------ HTTP

    def request(
        self, method: str, path: str, body: Mapping[str, Any] | None = None
    ) -> tuple[int, dict]:
        url = f"{self.base_url}{path}"
        data = json.dumps(body).encode() if body is not None else b""
        headers = signed_platform_headers(
            method,
            url,
            headers={
                "Content-Type": "application/json",
                "X-Tenant-ID": self.tenant_id,
                # Names the identity the worker acts as. The authorizer resolves WHO is
                # calling from the identity proof, never from this header.
                "X-Source-Service": SOURCE_SERVICE,
            },
            body=data,
            credentials=self._credentials,
            region=self._region,
        )
        req = urllib.request.Request(url, data=data or None, headers=headers, method=method)
        try:
            with self._open(req, timeout=TIMEOUT_SECONDS) as resp:  # noqa: S310  # nosec B310 — signed platform URL
                raw = resp.read()
                return resp.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                parsed = json.loads(raw) if raw else {}
            except ValueError:
                parsed = {}
            return exc.code, parsed if isinstance(parsed, dict) else {}
        except (urllib.error.URLError, TimeoutError, OSError):
            raise PlatformError(f"{method} {path.split('?')[0]} is unreachable") from None

    @staticmethod
    def _error_of(payload: Mapping[str, Any]) -> tuple[str, str]:
        error = (payload or {}).get("error")
        if isinstance(error, Mapping):
            return str(error.get("code") or ""), str(error.get("message") or "")
        return "", ""

    def _ok(self, method: str, path: str, body: Mapping[str, Any] | None = None) -> dict:
        status, payload = self.request(method, path, body)
        if not 200 <= status < 300:
            code, message = self._error_of(payload)
            raise PlatformError(
                f"{method} {path.split('?')[0]} answered {status} {code}: {message}".strip(),
                status=status,
                code=code,
            )
        data = (payload or {}).get("data")
        return data if isinstance(data, dict) else {}

    # ------------------------------------------------------------ credentials

    def box_token(self, integration_id: str) -> str:
        """The Box access token of ``integration_id`` (cached for :data:`TOKEN_TTL_SECONDS`)."""
        cached = self._tokens.get(integration_id)
        if cached is not None and self._clock() < cached[0]:
            return cached[1]
        data = self._ok("POST", f"/integrations/{quote(integration_id, safe='')}/resolve", {})
        if str(data.get("provider") or "").casefold() != "box":
            raise PlatformError("the integration is not a Box integration", status=400)
        secret_arn = str(data.get("secretArn") or "")
        if not secret_arn:
            raise PlatformError("the integrations service returned no secret reference")
        if self._secrets is None:
            import boto3

            self._secrets = boto3.client("secretsmanager")
        value = self._secrets.get_secret_value(
            SecretId=secret_arn, VersionStage=str(data.get("versionStage") or "AWSCURRENT")
        )
        try:
            token = json.loads(value["SecretString"]).get("accessToken")
        except (KeyError, TypeError, ValueError, AttributeError):
            # Never echo the secret: name only what is wrong with its shape.
            raise PlatformError("the Box integration's credentials are unreadable") from None
        if not isinstance(token, str) or not token:
            raise NotSignedIn("nobody has signed in to Box with this integration")
        self._tokens[integration_id] = (self._clock() + TOKEN_TTL_SECONDS, token)
        return token

    def forget_token(self, integration_id: str) -> None:
        """Read the secret again on the next call (a 401: the refresher swapped the token)."""
        self._tokens.pop(integration_id, None)

    # ----------------------------------------------------------------- assets

    def find_asset(self, root_id: str, key: str) -> str | None:
        """The asset registered at ``key`` under the root ``root_id`` (the connector's own id),
        or ``None`` while there is none (not registered yet, or waiting on a duplicate review)."""
        path = f"/assets/by-location?rootId={quote(root_id, safe='')}&key={quote(key, safe='')}"
        status, payload = self.request("GET", path)
        if status == 404:
            return None
        if not 200 <= status < 300:
            code, message = self._error_of(payload)
            raise PlatformError(
                f"GET /assets/by-location answered {status} {code}: {message}".strip(),
                status=status,
                code=code,
            )
        data = (payload or {}).get("data")
        asset_id = data.get("assetId") if isinstance(data, dict) else None
        return str(asset_id) if asset_id else None

    def put_source_facts(self, asset_id: str, facts: Mapping[str, Any]) -> str:
        """Report ``facts`` (camelCase body). ``ok``; ``stale`` for 409
        ``SOURCE_FACTS_STALE`` (a newer report is stored, nothing to do); ``missing`` for
        a 404 (the asset is gone). Any other refusal raises."""
        path = f"/assets/{quote(asset_id, safe='')}/source-facts"
        status, payload = self.request("PUT", path, facts)
        if 200 <= status < 300:
            return "ok"
        code, message = self._error_of(payload)
        if status == 409 and code == "SOURCE_FACTS_STALE":
            return "stale"
        if status == 404:
            return "missing"
        raise PlatformError(
            f"PUT /assets/{{id}}/source-facts answered {status} {code}: {message}".strip(),
            status=status,
            code=code,
        )

    # ------------------------------------------------------------------- sync

    def report_sync(
        self,
        sync_id: str,
        *,
        status: str,
        stats: Mapping[str, int] | None = None,
        failures: list[dict[str, str]] | None = None,
        succeeded: list[str] | None = None,
        message: str | None = None,
    ) -> None:
        body: dict[str, Any] = {"status": status}
        if stats:
            body["stats"] = dict(stats)
        if failures:
            body["failures"] = failures
        if succeeded:
            body["succeeded"] = succeeded
        if message:
            body["message"] = message
        self._ok(
            "POST",
            f"/connectors/{quote(self.connector_id, safe='')}/sync/{quote(sync_id, safe='')}/report",
            body,
        )


def from_environment() -> Platform:
    return Platform(
        base_url=os.environ["PLATFORM_API_BASE_URL"],
        tenant_id=os.environ["TENANT_ID"],
        connector_id=os.environ["CONNECTOR_ID"],
    )
