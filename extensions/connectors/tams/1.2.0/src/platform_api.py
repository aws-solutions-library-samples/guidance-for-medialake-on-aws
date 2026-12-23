"""Everything the worker says to the platform API, and how it learns its TAMS credentials.

Every call is SigV4-signed by the connector's role and carries the signed service
identity (``X-ML-Identity-Proof``, a presigned ``sts:GetCallerIdentity`` minted by the
vendored :mod:`identity_proof`), exactly as the S3 connector signs its calls: the custom
authorizer verifies the proof at STS and binds this connector's role to its tenant's
``connector-worker``.

* **Integrations** — ``POST /integrations/{id}/resolve`` turns ``integrationId`` into a
  Secrets Manager reference; the secret (endpoint, token URL, client id and secret,
  scopes) is read with the connector role and held in memory only.
* **Assets** — registering a source's asset when it is watched (``POST /assets`` with
  its source location, falling back to ``GET /assets/by-location``).

1.0.0 calls nothing else: the media timeline, the derived assets, their own store
Sources and the renditions snapshot are the TAMS pipelines' work.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import quote

from caller_proof import add_caller_proof
from identity_proof import IDENTITY_PROOF_HEADER, audience_for_url, mint_identity_proof
from shared_utilities.tams import TamsHttpClientConfig, tams_config_from_credentials
from source_location import PROVIDER, source_identity_uri, source_location

SOURCE_SERVICE = "connector-worker"
#: Below API Gateway's 29 s integration limit, so a slow call answers rather than hangs.
TIMEOUT_SECONDS = 15


class PlatformError(RuntimeError):
    """A platform call failed; ``status`` is the HTTP status (0 for no response)."""

    def __init__(self, message: str, *, status: int = 0, code: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def _default_credentials() -> Any:
    import botocore.session

    credentials = botocore.session.Session().get_credentials()
    if credentials is None:
        raise PlatformError("AWS credentials are unavailable to sign platform calls")
    return credentials.get_frozen_credentials()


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
        credentials: Callable[[], Any] = _default_credentials,
        region: str | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.tenant_id = tenant_id
        self.connector_id = connector_id
        self._secrets = secrets_client
        self._open = opener or urllib.request.urlopen
        self._credentials = credentials
        self._region = region or os.environ.get("AWS_REGION") or "us-east-1"

    # ------------------------------------------------------------------ HTTP

    def _signed_headers(self, method: str, url: str, data: bytes) -> dict[str, str]:
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest

        credentials = self._credentials()
        headers = {
            "Content-Type": "application/json",
            "X-Tenant-ID": self.tenant_id,
            # Names the identity the worker acts as. The authorizer resolves WHO is
            # calling from the identity proof, never from this header.
            "X-Source-Service": SOURCE_SERVICE,
            # Identity proof first (inside the signature), then SigV4.
            IDENTITY_PROOF_HEADER: mint_identity_proof(
                audience=audience_for_url(url), credentials=credentials, region=self._region
            ),
        }
        request = AWSRequest(method=method, url=url, data=data, headers=headers)
        # And the caller proof, inside the signature: the authorizer binds
        # connector-worker to this connector's role and tenant (service-caller-proof
        # design, section 9) once the deployment requires proofs from it.
        add_caller_proof(request, credentials)
        SigV4Auth(credentials, "execute-api", self._region).add_auth(request)
        return dict(request.headers)

    def request(
        self, method: str, path: str, body: Mapping[str, Any] | None = None
    ) -> tuple[int, dict]:
        url = f"{self.base_url}{path}"
        data = json.dumps(body).encode() if body is not None else b""
        req = urllib.request.Request(
            url,
            data=data or None,
            headers=self._signed_headers(method, url, data),
            method=method,
        )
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
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise PlatformError(f"{method} {path.split('?')[0]} is unreachable") from exc

    def _ok(self, method: str, path: str, body: Mapping[str, Any] | None = None) -> dict:
        status, payload = self.request(method, path, body)
        if status >= 300 or status < 200:
            error = (payload or {}).get("error") or {}
            code = str(error.get("code") or "") if isinstance(error, dict) else ""
            message = str(error.get("message") or "") if isinstance(error, dict) else ""
            raise PlatformError(
                f"{method} {path.split('?')[0]} answered {status} {code}: {message}".strip(),
                status=status,
                code=code,
            )
        data = (payload or {}).get("data")
        return data if isinstance(data, dict) else {}

    # ------------------------------------------------------------ credentials

    def tams_config(self, integration_id: str) -> TamsHttpClientConfig:
        """Resolve ``integration_id`` to an in-memory TAMS client configuration."""
        data = self._ok("POST", f"/integrations/{quote(integration_id, safe='')}/resolve", {})
        if str(data.get("provider") or "").casefold() != "tams":
            raise PlatformError("the integration is not a TAMS integration", status=400)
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
            return tams_config_from_credentials(json.loads(value["SecretString"]))
        except (KeyError, TypeError, ValueError) as exc:
            # Never echo the secret: name only what is wrong with its shape. The parsing
            # is shared with the integrations service's connection probe.
            raise PlatformError("the TAMS integration's credentials are incomplete") from exc

    # ----------------------------------------------------------------- assets

    def register_source_asset(
        self,
        *,
        source_id: str,
        endpoint: str,
        flow_id: str,
        title: str,
        media_type: str,
        media_format: str | None = None,
    ) -> str:
        """Register (or find) the one asset a Source becomes.

        Its source location's ``uri`` (``source://{tamsHost}/{sourceId}``, see
        :mod:`source_location`) is the asset's identity, so registering again returns
        the same asset.
        """
        uri = source_identity_uri(endpoint, source_id)
        classification: dict[str, Any] = {"mediaType": media_type}
        if media_format:
            classification["format"] = media_format
        data = self._ok(
            "POST",
            "/assets",
            {
                "source": "connector",
                "connectorId": self.connector_id,
                "title": title,
                "storageLocation": source_location(endpoint, source_id, flow_id),
                "classification": classification,
            },
        )
        asset_id = data.get("assetId") or (data.get("asset") or {}).get("assetId")
        if not asset_id:
            # A repeat registration may answer without naming the asset; the
            # location index does.
            found = self._ok(
                "GET", f"/assets/by-location?provider={PROVIDER}&storageUri={quote(uri, safe='')}"
            )
            asset_id = found.get("assetId")
        if not asset_id:
            raise PlatformError("the source's asset could not be registered")
        return str(asset_id)


def from_environment() -> Platform:
    return Platform(
        base_url=os.environ["PLATFORM_API_BASE_URL"],
        tenant_id=os.environ["TENANT_ID"],
        connector_id=os.environ["CONNECTOR_ID"],
    )
