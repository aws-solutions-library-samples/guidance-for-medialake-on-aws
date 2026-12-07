"""Signed Review Service → Entity Service calls.

Exactly one call lives here: recording the keep-distinct constraint a
``reject_not_person`` outcome produces. It is a cross-service call rather than a table
write for the ordinary reason — the Entity Service owns the match-exclusion rows and a second
writer of them would drift the first time the layout changes — and it is made by the
*Review Service* rather than by the pipeline for a specific one:

**A keep-distinct decision must survive a pipeline that is no longer listening.** A
reviewer can decide a review long after its Step Functions execution timed out, and
identity reviews can be raised outside a pipeline entirely. If the suppression travelled
only on the typed callback, those decisions would be recorded as decisions and then
silently fail to suppress anything — the worst shape of this bug, because the reviewer
sees success and the matcher keeps proposing the pairing they just rejected.

Naming, merging and face attachment deliberately do **not** live here. They travel back
to the pipeline on the callback and are applied by ``identity-apply`` under the
pipeline's own identity, which is why ``reviews-service`` holds exactly one capability:
a compromised Review Service cannot rename people.

"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

__all__ = [
    "SOURCE_SERVICE",
    "EntityCallError",
    "merge_identity",
    "record_negative_constraint",
]

#: The registry identity this service signs as. Must match the ``SERVICE#`` entry seeded
#: by ``_seed_service_registry`` or every call fails closed with an opaque 403.
SOURCE_SERVICE = "reviews-service"

#: Short. The caller is a synchronous API request a reviewer is waiting on, and a slow
#: Entity Service should surface as a retryable error rather than as a decision route
#: that hangs until API Gateway gives up.
_TIMEOUT_SECONDS = 5


class EntityCallError(RuntimeError):
    """An Entity Service call did not succeed."""


def _entities_base_url() -> str:
    url = os.environ.get("ENTITIES_API_URL") or os.environ.get("ASSETS_API_URL") or ""
    if not url:
        raise EntityCallError(
            "ENTITIES_API_URL is not set, so a keep-distinct decision cannot be "
            "recorded. Refusing rather than dropping it: the reviewer's decision would "
            "otherwise look successful while suppressing nothing."
        )
    return url.rstrip("/")


def record_negative_constraint(
    *,
    tenant_id: str,
    entity_a: str,
    entity_b: str,
    review_id: str,
    scope: str | None = None,
    expires_at: str | None = None,
) -> dict[str, Any]:
    """``POST /entities/match-exclusions`` — record "these are different people".

    ``scope`` and ``expires_at`` are omitted by default **on purpose**: the Entity
    Service owns the policy (tenant scope, +180 days), so there is one place it lives.
    Passing them from here would put a second copy of the policy in the service that
    does not own the row.

    Raises:
        EntityCallError: on any non-2xx. The caller lets this fail the decision request
            rather than absorbing it — see the module docstring.
    """
    url = f"{_entities_base_url()}/entities/match-exclusions"
    body: dict[str, Any] = {
        "entityA": entity_a,
        "entityB": entity_b,
        "authorization": {"reviewId": review_id},
    }
    if scope:
        body["scope"] = scope
    if expires_at:
        body["expiresAt"] = expires_at
    return _signed_post(url, tenant_id, body)


def merge_identity(
    *, tenant_id: str, loser_entity_id: str, survivor_entity_id: str, review_id: str
) -> dict[str, Any]:
    """``POST /entities/{loser}/merge`` — apply a reviewer's ``merge_into``.

    Only for a merge review no pipeline waits on. The merge route
    admits this service id with the review id it applies, and converges on a retry.

    Raises:
        EntityCallError: on any non-2xx.
    """
    url = f"{_entities_base_url()}/entities/{loser_entity_id}/merge"
    body = {"mergedInto": survivor_entity_id, "authorization": {"reviewId": review_id}}
    return _signed_post(url, tenant_id, body)


def _signed_post(url: str, tenant_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """SigV4-sign and POST, returning the parsed body.

    Tenant identity rides the signature-covered header, never the body — the same rule
    every other cross-service call in the platform follows.
    """
    from botocore.awsrequest import AWSRequest
    from botocore.session import Session as BotocoreSession

    from shared_utilities.service_signing import sign_platform_request

    payload = json.dumps(body).encode()
    headers = {
        "Content-Type": "application/json",
        "X-Tenant-ID": tenant_id,
        "X-Source-Service": SOURCE_SERVICE,
    }
    aws_request = AWSRequest(method="POST", url=url, headers=headers, data=payload)
    credentials = BotocoreSession().get_credentials()
    if credentials is None:
        raise EntityCallError("no AWS credentials available for SigV4 signing")
    sign_platform_request(
        aws_request,
        credentials=credentials.get_frozen_credentials(),
        region=os.environ.get("AWS_REGION", "us-east-1"),
    )

    request = urllib.request.Request(  # noqa: S310  # nosec B310
        url, data=payload, headers=dict(aws_request.headers), method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:  # noqa: S310  # nosec B310
            raw = response.read().decode()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode()[:500]
        except Exception:  # noqa: BLE001 - the status is the actionable part
            detail = ""
        raise EntityCallError(f"POST {url} failed: HTTP {exc.code} {detail}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise EntityCallError(f"POST {url} failed: {exc}") from exc
