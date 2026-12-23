"""Names for activity actors that reach the audit service without one.

Labels are denormalized at emit time, and an emitted label always wins. But a worker or a
table-stream relay runs with no request context, so its events name the actor by id only
(``user:<sub>``): a collection change, a pipeline deploy finished by the deploy worker.
For those the ingest worker asks the Users service for the person's name, the way any
domain asks another a question: ``GET /users/{id}``, SigV4-signed as ``audit-service``
(ceiling ``users:read``) with the event's tenant in ``X-Tenant-ID``.

Best effort by design. The name is a label for people reading the log; the record is the
id. A failed or refused lookup leaves the id and is not retried for a minute, so a Users
outage never slows or fails ingest. A found name is cached for ten minutes per tenant and
user, so one busy actor costs one call per warm container.
"""

from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request
from typing import Any

from aws_lambda_powertools import Logger

logger = Logger(child=True)

#: Names this caller to the authorizer's IAM strategy (``SERVICE#audit-service``).
SOURCE_SERVICE = "audit-service"

_TIMEOUT_SECONDS = 3
_FOUND_TTL_SECONDS = 600
_MISS_TTL_SECONDS = 60
_MAX_ENTRIES = 5000

#: (tenant, user) -> (expires at, label); "" is a remembered miss.
_cache: dict[tuple[str, str], tuple[float, str]] = {}


def reset_cache() -> None:
    _cache.clear()


def with_actor_label(tenant_id: str, detail: dict[str, Any]) -> dict[str, Any]:
    """``detail`` with its user actor named, or ``detail`` itself when nothing changes."""
    activity = detail.get("activity")
    if not isinstance(activity, dict):
        return detail
    actor = activity.get("actor")
    if not isinstance(actor, dict) or actor.get("label") or actor.get("type") != "user":
        return detail
    user_id = str(actor.get("id") or "").partition(":")[2]
    if not user_id:
        return detail
    label = _lookup(tenant_id, user_id)
    if not label:
        return detail
    return {**detail, "activity": {**activity, "actor": {**actor, "label": label}}}


def _lookup(tenant_id: str, user_id: str) -> str:
    from shared_utilities.service_urls import ServicePaths, base_url_configured, service_url

    # Optional by design: without the shared API address the id stays the label.
    if not tenant_id or not base_url_configured():
        return ""
    key = (tenant_id, user_id)
    now = time.monotonic()
    hit = _cache.get(key)
    if hit and hit[0] > now:
        return hit[1]
    label, ttl = "", _MISS_TTL_SECONDS
    url = service_url(ServicePaths.USERS, urllib.parse.quote(user_id, safe=""))
    try:
        body = _get(url, tenant_id)
        user = body.get("data", body) if isinstance(body, dict) else {}
        given = str(user.get("givenName") or "").strip()
        family = str(user.get("familyName") or "").strip()
        label = " ".join(part for part in (given, family) if part) or str(user.get("email") or "")
        ttl = _FOUND_TTL_SECONDS
    except Exception:  # noqa: BLE001 - a label is optional; the id stays the record
        logger.warning("Actor name lookup failed", extra={"tenant_id": tenant_id})
    if len(_cache) >= _MAX_ENTRIES:
        _cache.clear()
    _cache[key] = (now + ttl, label)
    return label


def _get(url: str, tenant_id: str) -> dict[str, Any]:
    """One signed GET to the shared API; raises on any non-2xx answer."""
    from botocore.awsrequest import AWSRequest
    from botocore.session import Session as BotocoreSession

    from shared_utilities.service_signing import sign_platform_request

    headers = {"X-Tenant-ID": tenant_id, "X-Source-Service": SOURCE_SERVICE}
    request = AWSRequest(method="GET", url=url, headers=headers)
    credentials = BotocoreSession().get_credentials()
    if credentials is None:
        raise RuntimeError("no AWS credentials available for SigV4 signing")
    sign_platform_request(
        request,
        credentials=credentials.get_frozen_credentials(),
        region=os.environ.get("AWS_REGION", "us-east-1"),
    )
    http = urllib.request.Request(url, headers=dict(request.headers), method="GET")
    with urllib.request.urlopen(http, timeout=_TIMEOUT_SECONDS) as response:  # noqa: S310  # nosec B310
        return json.loads(response.read().decode() or "{}")
