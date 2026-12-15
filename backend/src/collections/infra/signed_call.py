"""SigV4-signed internal GET to a platform service, on this service's own identity.

Collections reads the user, team and team-admin directories this way (the people picker and the
team-role lookup). Both reads are a convenience of the caller's request: a failure is reported
as ``None`` and the caller decides how to degrade (an empty picker, or the lowest team role).
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

from aws_lambda_powertools import Logger

logger = Logger(child=True)

#: Identifies this service to the authorizer's IAM strategy, which normalises it
#: to ``collections-service`` and looks up that identity's ``allowedActions``.
#: REQUEST authorizers do not receive the caller's IAM userArn, so without this
#: header the signed call cannot be attributed and fails closed.
SOURCE_SERVICE = "CollectionsService"

#: Directory reads are a request-path convenience. A slow identity service must not hold the
#: share dialog, or every request that needs a team role, open.
TIMEOUT_SECONDS = 5


def signed_get(url: str, tenant_id: str) -> dict[str, Any] | None:
    """Perform a SigV4-signed internal GET, or return None on any failure."""
    from botocore.awsrequest import AWSRequest
    from botocore.session import Session as BotocoreSession

    from shared_utilities.service_signing import sign_platform_request

    headers = {
        "Content-Type": "application/json",
        "X-Tenant-ID": tenant_id,
        "X-Source-Service": SOURCE_SERVICE,
    }

    try:
        aws_request = AWSRequest(method="GET", url=url, headers=headers)
        raw_credentials = BotocoreSession().get_credentials()
        if raw_credentials is None:
            logger.error("No AWS credentials available for SigV4 signing")
            return None
        sign_platform_request(
            aws_request,
            credentials=raw_credentials.get_frozen_credentials(),
            region=os.environ.get("AWS_REGION", "us-east-1"),
        )

        request = urllib.request.Request(  # noqa: S310  # nosec B310
            url,
            headers=dict(aws_request.headers),
            method="GET",
        )
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310  # nosec B310
            return json.loads(response.read().decode())
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        # Includes HTTPError (a URLError subclass): a 403 here means this service's
        # registry identity lacks the capability, which is a deployment problem, not
        # a caller problem — so it must not surface as the caller's failure.
        logger.warning("Internal directory read failed", extra={"url": url, "error": str(exc)})
        return None
