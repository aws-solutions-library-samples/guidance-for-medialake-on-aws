"""Pipelines' manual-run route, called as the user who pressed the action.

``PipelineRunner`` of :mod:`domain.actions_service` over the shared API Gateway. The call is
SigV4 signed with the Collections identity and names the person on whose behalf it runs:

* ``X-Source-Service: CollectionsService`` and ``X-Tenant-ID``;
* ``X-On-Behalf-Of-User``: the caller;
* ``X-On-Behalf-Of-Teams``: the caller's team ids;
* ``X-On-Behalf-Of-Permissions``: ``pipelines:execute`` only. The authorizer's effective set is
  the service ceiling intersected with these, so the call can do what the caller can do and the
  header stays small. The caller's other permissions have no use on this route.

Every identity header is set before signing, so each is inside the signature
(:func:`shared_utilities.service_signing.sign_platform_request`). Pipelines then authorizes the
``trigger`` action on the effective permissions (``pipelines/infra/authorization.py``).
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import quote

from aws_lambda_powertools import Logger
from domain.actions_service import (
    PIPELINES_EXECUTE_PERMISSION,
    PipelineCallError,
    RunStarted,
)
from domain.item_access import Caller
from infra.signed_call import SOURCE_SERVICE

from shared_utilities.service_signing import on_behalf_of_context_headers
from shared_utilities.service_urls import ServicePaths, service_url

logger = Logger(child=True)

#: Starting a run only enqueues it; Pipelines does not wait for the execution.
TIMEOUT_SECONDS = 10


def identity_headers(
    tenant_id: str, user_id: str, *, teams: list[str] | tuple[str, ...] = ()
) -> dict[str, str]:
    """The headers that make a signed call an on-behalf-of call. Set before signing.

    The caller's team ids ride along (``X-On-Behalf-Of-Teams``) so Pipelines can evaluate
    team-scoped pipeline grants for the person who pressed the action. Only the forwarding is
    wired here; what Pipelines does with it is Pipelines' authorization. The tenant-admin flag
    is not relayed: Collections' ceiling does not hold ``collections:admin`` for this call.
    """
    return {
        "Content-Type": "application/json",
        "X-Tenant-ID": tenant_id,
        "X-Source-Service": SOURCE_SERVICE,
        "X-On-Behalf-Of-User": user_id,
        "X-On-Behalf-Of-Permissions": PIPELINES_EXECUTE_PERMISSION,
        **on_behalf_of_context_headers(teams),
    }


def _sign_and_send(
    method: str, url: str, headers: dict[str, str], body: bytes | None
) -> tuple[int, bytes]:
    """One signed request. Returns ``(status, body)``; raises ``OSError`` family on no answer."""
    from botocore.awsrequest import AWSRequest
    from botocore.session import Session as BotocoreSession

    from shared_utilities.service_signing import sign_platform_request

    aws_request = AWSRequest(method=method, url=url, headers=headers, data=body)
    credentials = BotocoreSession().get_credentials()
    if credentials is None:
        raise OSError("no AWS credentials available for SigV4 signing")
    sign_platform_request(
        aws_request,
        credentials=credentials.get_frozen_credentials(),
        region=os.environ.get("AWS_REGION", "us-east-1"),
    )
    request = urllib.request.Request(  # noqa: S310  # nosec B310
        url, data=body, headers=dict(aws_request.headers), method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310  # nosec B310
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def _decode(raw: bytes) -> dict[str, Any]:
    try:
        decoded = json.loads(raw.decode() or "{}")
    except (ValueError, UnicodeError):
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _first(data: dict[str, Any], *names: str) -> str | None:
    for name in names:
        value = data.get(name)
        if isinstance(value, str) and value:
            return value
    return None


class SignedPipelineRunner:
    """The Pipelines client for one tenant."""

    def __init__(self, tenant_id: str, *, send=_sign_and_send) -> None:
        self._tenant_id = tenant_id
        self._send = send

    def run(self, pipeline_id: str, run_input: dict[str, Any], *, caller: Caller) -> RunStarted:
        url = service_url(f"{ServicePaths.PIPELINES}/{quote(pipeline_id, safe='')}/executions")
        payload = json.dumps({"input": run_input}).encode()
        headers = identity_headers(self._tenant_id, caller.user_id, teams=list(caller.team_roles))
        try:
            status, raw = self._send("POST", url, headers, payload)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
            logger.warning("Pipelines call failed", extra={"pipeline_id": pipeline_id})
            raise PipelineCallError(
                0, "UNAVAILABLE", f"Pipelines could not be reached: {error}"
            ) from error
        answer = _decode(raw)
        if 200 <= status < 300:
            data = answer.get("data")
            data = data if isinstance(data, dict) else answer
            return RunStarted(
                execution_id=_first(data, "executionId", "execution_id"),
                run_group_id=_first(data, "runGroupId", "run_group_id"),
            )
        error_body = answer.get("error")
        if not isinstance(error_body, dict):
            error_body = {}
        raise PipelineCallError(
            status,
            str(error_body.get("code") or f"HTTP_{status}"),
            str(error_body.get("message") or f"Pipelines answered {status}"),
        )
