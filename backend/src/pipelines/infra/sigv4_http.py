"""IAM SigV4 GET against the platform's shared API Gateway, for worker code.

The pipelines domain already had one SigV4 caller — ``infra/catalog_client.py`` —
but that module is the DESIGN-TIME nodes-catalog client, and a guardrail
(``tests/pipelines/test_catalog_boundaries.py``) forbids execution-time workers from
importing it: a worker that depends on the catalog is a worker that fails when the
catalog is down. The signing itself is not catalog-specific, so it lives here, with
nothing else attached.

Headers that MUST be in the signed set (applied before ``add_auth``):

* ``X-Source-Service: pipelines-api`` — the shared authorizer resolves the calling
  service from it (``SERVICE#pipelines-api``), whose allowedActions ceiling gates the
  capability (``assets:read`` for the reads the trigger reconciler makes).
* ``X-Tenant-ID`` — the authorizer requires it for a service principal and denies
  the call when absent.
"""

from __future__ import annotations

import os
from typing import Any

import botocore.session
import requests
from botocore.awsrequest import AWSRequest

from shared_utilities.service_signing import sign_platform_request

_SIGV4_SERVICE = "execute-api"
_SOURCE_SERVICE = "pipelines-api"
_DEFAULT_TIMEOUT_SECONDS = 10.0


def signed_get(
    url: str,
    *,
    tenant_id: str,
    timeout: float = _DEFAULT_TIMEOUT_SECONDS,
    region: str | None = None,
) -> requests.Response:
    """Send a SigV4-signed GET as the ``pipelines-api`` service for ``tenant_id``."""
    region = region or os.environ.get("AWS_REGION", "us-east-1")
    headers: dict[str, Any] = {
        "X-Source-Service": _SOURCE_SERVICE,
        "X-Tenant-ID": tenant_id,
    }
    credentials = botocore.session.Session().get_credentials()
    aws_request = AWSRequest(method="GET", url=url, headers=headers)
    sign_platform_request(aws_request, credentials=credentials, region=region)
    return requests.get(url, headers=dict(aws_request.headers), timeout=timeout)
