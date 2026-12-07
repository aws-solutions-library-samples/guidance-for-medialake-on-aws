"""IAM SigV4-signed HTTP helper for service-to-service calls.

The shared ``HttpClient`` does not sign requests; cross-service calls through the
shared API Gateway use IAM SigV4 (``execute-api``) — the same pattern as the
Prompts Service gateways. This is a thin botocore-signed ``requests`` wrapper
used by the execution-verification gateway.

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

    Raises ``requests.RequestException`` on network/timeout failures so callers
    can fail closed.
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
