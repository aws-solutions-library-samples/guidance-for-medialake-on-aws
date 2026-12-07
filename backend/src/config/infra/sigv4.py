"""IAM SigV4-signed HTTP helper for service-to-service calls.

The shared ``HttpClient`` does not sign requests; cross-service calls through the
shared API Gateway use IAM SigV4 (``execute-api``). This is a thin
botocore-signed ``requests`` wrapper, used here by the Schema gateway that backs
the Search Profile field catalog.

Duplicated from ``prompts/infra/sigv4.py`` rather than shared: domains are
independently packaged and share no code outside the layer. The two copies must
stay behaviourally identical — both depend on the authorizer's IAM strategy
requiring ``X-Source-Service`` + ``X-Tenant-ID``.

"""

from __future__ import annotations

import os
import re

import botocore.session
import requests
from botocore.awsrequest import AWSRequest

from shared_utilities.service_signing import sign_platform_request

_SERVICE = "execute-api"

# Which of its role's service ids this caller acts as. The custom authorizer's IAM
# strategy identifies the caller from the signed identity proof (its IAM role, see
# ``shared_utilities.service_signing``); this header only SELECTS among the ids that
# role is bound to, so naming an id the role does not carry is refused, never
# trusted. Must match a ``SERVICE#{id}`` record seeded in ``ApiStack``.
_SOURCE_SERVICE = "config-api"

_TRAILING_STAGE = re.compile(r"/v1/?$")


def _current_tenant_id() -> str:
    """Tenant of the in-flight request, or ``""`` outside a request context.

    Read defensively: these gateways are also reachable from worker code where
    no request context has been populated, and a missing context must not raise
    here — the authorizer is the thing that decides, and it fails closed.
    """
    try:
        from shared_utilities import get_current_context  # noqa: PLC0415 — test seam

        return (get_current_context().tenant_id or "").strip()
    except Exception:  # noqa: BLE001 — absence of a context is not an error here
        return ""


def service_base_url(endpoint: str) -> str:
    """Normalize a service endpoint to a base URL with no stage suffix.

    The CDK wires ``*_SERVICE_ENDPOINT`` to the API's stage URL, which already
    ends in ``/v1/``. Callers build paths as ``{base}/v1/...``, so a bare
    ``rstrip('/')`` leaves ``/v1/v1/...`` — a 403 from API Gateway on a path that
    matches no resource, which a fail-closed gateway then reports as its
    dependency being down. Mirrors the Models Service's
    ``getPromptServiceEndpoint`` normalization so both directions agree.
    """
    return _TRAILING_STAGE.sub("", (endpoint or "").strip()).rstrip("/")


def signed_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: str | None = None,
    timeout: float = 10.0,
    region: str | None = None,
    tenant_id: str | None = None,
) -> requests.Response:
    """Send an IAM SigV4-signed request and return the raw ``requests.Response``.

    Two headers must be inside the SigV4 signed set, so both are applied BEFORE
    ``add_auth``:

    * ``X-Source-Service`` names this caller so the authorizer's IAM strategy can
      resolve this service's identity and its configured capability ceiling.
    * ``X-Tenant-ID`` scopes that service principal to a tenant. The IAM strategy
      **requires** it (``_resolve_service_tenant``) and denies the call outright
      when it is absent — it no longer defaults an omitted tenant to the reserved
      ``system`` partition. Absence is a 401, not a 403, so a fail-closed gateway
      reports it as "the Schema Service did not resolve" and it reads like the
      dependency is down (found live: every schema-pinned prompt imported as
      ``created_inactive`` with ``PROMPTS-018 … (HTTP 401)``).

    The tenant is taken from the explicit argument when given, otherwise from the
    in-flight request context, so callers that already hold a tenant (the
    Pipelines gateway) and callers that do not (the Schema gateway, several
    frames below the handler) both send it.

    Raises ``requests.RequestException`` on network/timeout failures so callers
    can fail closed.
    """
    region = region or os.environ.get("AWS_REGION", "us-east-1")
    request_headers = dict(headers or {})
    if not any(k.lower() == "x-source-service" for k in request_headers):
        request_headers["X-Source-Service"] = _SOURCE_SERVICE
    if not any(k.lower() == "x-tenant-id" for k in request_headers):
        resolved_tenant = (tenant_id or "").strip() or _current_tenant_id()
        if resolved_tenant:
            request_headers["X-Tenant-ID"] = resolved_tenant
    session = botocore.session.Session()
    credentials = session.get_credentials()
    aws_request = AWSRequest(method=method, url=url, data=body, headers=request_headers)
    sign_platform_request(aws_request, credentials=credentials, region=region)
    return requests.request(
        method,
        url,
        headers=dict(aws_request.headers),
        data=body,
        timeout=timeout,
    )
