"""Search's saved-match routes, called with the Collections service identity.

``SearchClient`` of :mod:`domain.rules_service` over the shared API Gateway: every call is SigV4
signed and carries ``X-Source-Service: CollectionsService`` and ``X-Tenant-ID`` (see
:mod:`infra.signed_call`), so Search sees a service caller of the tenant and the authorizer holds it
to the ``search.saved-matches:write`` capability of the ``collections-service`` identity. Search
never receives the end user's token, and the user's own permissions were checked by Collections.

A failure is never swallowed: an answer with an error status becomes a :class:`SearchCallError`
carrying Search's code and details, and so does a call that got no answer (status ``0``).
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import quote

from aws_lambda_powertools import Logger
from domain.rules_service import Registration, SearchCallError
from infra.signed_call import SOURCE_SERVICE

from shared_utilities.service_urls import ServicePaths, service_url

logger = Logger(child=True)

#: A registration validates and writes one row; it does not wait for the backfill.
TIMEOUT_SECONDS = 10

_BASE = f"{ServicePaths.SEARCH}/saved-matches"


def _sign_and_send(method: str, url: str, tenant_id: str, body: bytes | None) -> tuple[int, bytes]:
    """One signed request. Returns ``(status, body)``; raises ``OSError`` family on no answer."""
    from botocore.awsrequest import AWSRequest
    from botocore.session import Session as BotocoreSession

    from shared_utilities.service_signing import sign_platform_request

    headers = {
        "Content-Type": "application/json",
        "X-Tenant-ID": tenant_id,
        "X-Source-Service": SOURCE_SERVICE,
    }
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


class SignedSearchClient:
    """The Search client for one tenant."""

    def __init__(self, tenant_id: str, *, send=_sign_and_send) -> None:
        self._tenant_id = tenant_id
        self._send = send

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        url = service_url(path)
        payload = json.dumps(body).encode() if body is not None else None
        try:
            status, raw = self._send(method, url, self._tenant_id, payload)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
            logger.warning("Search call failed", extra={"method": method, "path": path})
            raise SearchCallError(
                0, "UNAVAILABLE", f"Search could not be reached: {error}"
            ) from error
        answer = _decode(raw)
        if 200 <= status < 300:
            data = answer.get("data")
            return data if isinstance(data, dict) else answer
        error_body = answer.get("error")
        if not isinstance(error_body, dict):
            error_body = {}
        raise SearchCallError(
            status,
            str(error_body.get("code") or f"HTTP_{status}"),
            str(error_body.get("message") or f"Search answered {status}"),
            error_body.get("details"),
        )

    @staticmethod
    def _registration(data: dict[str, Any]) -> Registration:
        return Registration(
            saved_match_id=str(data["savedMatchId"]),
            backfill_id=str(data["backfillId"]) if data.get("backfillId") else None,
            saved_match_version=int(data.get("savedMatchVersion", 0)),
        )

    def register(self, owner_ref: str, version: int, rule: dict[str, Any]) -> Registration:
        data = self._call(
            "PUT",
            f"{_BASE}/{quote(owner_ref, safe=':')}",
            {"savedMatchVersion": version, "rule": rule},
        )
        return self._registration(data)

    def deregister(self, owner_ref: str) -> None:
        self._call("DELETE", f"{_BASE}/{quote(owner_ref, safe=':')}")

    def backfill(self, owner_ref: str) -> Registration:
        data = self._call("POST", f"{_BASE}/{quote(owner_ref, safe=':')}/backfill")
        return self._registration(data)

    def preview(self, rule: dict[str, Any]) -> dict[str, Any]:
        return self._call("POST", f"{_BASE}/preview", {"rule": rule})
