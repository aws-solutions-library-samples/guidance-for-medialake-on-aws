"""IAM SigV4-signed HTTP helper for service-to-service calls.

The shared ``HttpClient`` does not sign requests; cross-service calls through the shared API
Gateway use IAM SigV4 (``execute-api``). Copied rather than imported from
``entities/infra/sigv4.py`` because each domain packages its own Lambda: a cross-domain import
would not resolve at runtime, only in a test that happens to have both on ``sys.path``.

Kept deliberately tiny for that reason. There is one behaviour here — sign, then send — and it
raises on transport failure so the caller can decide what a failure means. The rerank gateway
answers that with the fused ordering; a caller that must have the answer would answer
differently, which is exactly why this module does not decide.

"""

from __future__ import annotations

import os

import botocore.session
import requests
from botocore.awsrequest import AWSRequest

from shared_utilities.service_signing import sign_platform_request

_SERVICE = "execute-api"


def signed_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: str | None = None,
    timeout: float = 10.0,
    region: str | None = None,
) -> requests.Response:
    """Send an IAM SigV4-signed request and return the raw ``requests.Response``.

    Raises ``requests.RequestException`` on network or timeout failures, so the caller fails
    on its own terms rather than on this module's guess about what a failure costs.
    """
    region = region or os.environ.get("AWS_REGION", "us-east-1")
    request_headers = dict(headers or {})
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
