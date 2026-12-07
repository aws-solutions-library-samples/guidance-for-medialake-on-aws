"""Agent Fabric — the prompts version reader for the copy at publish.

A SigV4-signed ``GET {MEDIALAKE_API_ENDPOINT}/prompts/{promptId}/versions/{version}``
as the ``agents-api`` service for the caller's tenant. It returns the version's
content fields and ``contentDigest``, which the resolver checks against the
projection. Publish is the only caller; runs never read the prompts domain
(cross-domain reads go through the prompts API).

A failed read raises ``PromptReadFailed`` (503, retryable): a publish never
proceeds without the copy.
"""

from __future__ import annotations

import os
import urllib.parse
from typing import Any

from aws_lambda_powertools import Logger
from domain.errors import FabricError, SharedErrorCode

_logger = Logger(child=True)

#: The prompt content fields a version carries (prompts ``_ContentResponse``).
CONTENT_FIELDS = (
    "category",
    "modalityIo",
    "capabilityRequirements",
    "segments",
    "templateVariables",
    "slots",
    "outputContract",
    "invocationContext",
    "metadata",
)


class PromptReadFailed(FabricError):
    def __init__(self, message: str = "the prompts service could not be read") -> None:
        super().__init__(
            SharedErrorCode.SERVICE_UNAVAILABLE,
            message,
            http_status=503,
            details={"retryAfterSeconds": 5},
        )


class PromptsClient:
    def __init__(self, base_url: str | None = None) -> None:
        self._base_url = (base_url or os.environ.get("MEDIALAKE_API_ENDPOINT", "")).strip()

    def read_version(self, *, tenant_id: str, prompt_id: str, version: int) -> dict[str, Any]:
        if not self._base_url:
            raise PromptReadFailed("MEDIALAKE_API_ENDPOINT is not configured")
        from shared_utilities.http_client import HttpClient, HttpClientConfig, RetryPolicy

        base = self._base_url.rstrip("/")
        path = f"/prompts/{urllib.parse.quote(prompt_id, safe='')}/versions/{int(version)}"
        client = HttpClient(
            config=HttpClientConfig(
                service_name="prompts-version-read",
                base_url=base,
                retry_policy=RetryPolicy.background(),
            )
        )
        try:
            response = client.get(path, headers=_sign(f"{base}{path}", tenant_id))
            if not response.ok:
                _logger.warning(
                    "prompt version read refused", extra={"status": response.status_code}
                )
                raise PromptReadFailed(f"prompt version read answered {response.status_code}")
            data = (response.json() or {}).get("data") or {}
        except PromptReadFailed:
            raise
        except Exception as exc:  # noqa: BLE001 — no copy, no publish
            _logger.warning("prompt version read failed", extra={"error": type(exc).__name__})
            raise PromptReadFailed() from exc
        finally:
            client.close()
        content = {k: data[k] for k in CONTENT_FIELDS if k in data}
        content["contentDigest"] = data.get("contentDigest", "")
        return content


def _sign(url: str, tenant_id: str) -> dict[str, str]:
    import botocore.session
    from botocore.awsrequest import AWSRequest

    from shared_utilities.caller_proof import proof_headers
    from shared_utilities.service_signing import sign_platform_request

    # The authorizer binds agents-api to its role (service-caller-proof).
    headers = {"X-Source-Service": "agents-api", "X-Tenant-ID": tenant_id, **proof_headers(url)}
    credentials = botocore.session.Session().get_credentials()
    if credentials is None:
        raise RuntimeError("no AWS credentials available for SigV4 signing")
    request = AWSRequest(method="GET", url=url, headers=headers)
    # The identity proof plus SigV4: the authorizer binds the caller by its role.
    sign_platform_request(
        request,
        credentials=credentials.get_frozen_credentials(),
        region=os.environ.get("AWS_REGION", "us-east-1"),
    )
    return dict(request.headers)
