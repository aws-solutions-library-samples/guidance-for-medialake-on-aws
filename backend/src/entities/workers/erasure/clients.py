"""Outbound calls the erasure worker makes.

Erasure is the one operation that has to reach every plane, so this module is
where the cross-service and cross-AWS calls live. Two rules hold throughout:

- **Every call is idempotent.** The worker is step-checkpointed and resumes at the
  step that failed, so each one will be replayed. "Already gone" is success
  everywhere — deleting a face that no longer exists, a prefix that is already
  empty, a row that was already removed.
- **Nothing here is best-effort.** A step that cannot complete raises, the record
  keeps its checkpoint, and the state machine retries. An erasure that silently
  skipped a plane is worse than one that visibly stalled: the first produces a
  completion record that is a lie, and the completion record is the artefact an
  auditor reads.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

logger = Logger(child=True)

ASSETS_API_URL = os.environ.get("ASSETS_API_URL", "")
REVIEWS_API_URL = os.environ.get("REVIEWS_API_URL", "")
SOURCE_SERVICE = "entities-erasure-worker"

_TIMEOUT_SECONDS = 20

#: Rekognition caps one ``DeleteFaces`` call. An identity has no stored-face cap, and
#: an orphan sweep deletes across identities, so every delete is chunked.
_DELETE_FACES_BATCH = 100

#: ``ListFaces`` page size — the API's own maximum.
_LIST_FACES_PAGE = 4096


class ErasureStepError(RuntimeError):
    """A step could not complete. The checkpoint stands and the step is retried."""


# ---------------------------------------------------------------------------
# Rekognition — stored face vectors
# ---------------------------------------------------------------------------


def _rekognition() -> Any:
    return boto3.client("rekognition")


def list_faces(collection_id: str) -> list[dict[str, Any]]:
    """Every vector in a collection, as ``{"FaceId", "ExternalImageId"}``.

    A missing collection is empty, not an error — the same rule as
    :func:`delete_faces`, for the same reason.
    """
    faces: list[dict[str, Any]] = []
    kwargs: dict[str, Any] = {"CollectionId": collection_id, "MaxResults": _LIST_FACES_PAGE}
    while True:
        try:
            response = _rekognition().list_faces(**kwargs)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ResourceNotFoundException":
                return faces
            raise
        faces.extend(
            {
                "FaceId": str(face.get("FaceId") or ""),
                "ExternalImageId": str(face.get("ExternalImageId") or ""),
            }
            for face in response.get("Faces") or []
            if face.get("FaceId")
        )
        token = response.get("NextToken")
        if not token:
            return faces
        kwargs["NextToken"] = token


def delete_faces(collection_id: str, face_ids: list[str]) -> int:
    """Delete stored vectors. Returns how many Rekognition reported deleted.

    A missing collection is success, not an error: ``enrollment_enabled`` may have
    been off for this deployment's whole life, in which case there is no collection
    and never was a vector — exactly the state erasure is trying to reach.
    """
    if not face_ids:
        return 0
    deleted = 0
    for start in range(0, len(face_ids), _DELETE_FACES_BATCH):
        chunk = face_ids[start : start + _DELETE_FACES_BATCH]
        try:
            response = _rekognition().delete_faces(CollectionId=collection_id, FaceIds=chunk)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code")
            if code == "ResourceNotFoundException":
                logger.info(
                    "Collection absent; no stored vectors to delete",
                    extra={"collection_id": collection_id},
                )
                return deleted
            raise ErasureStepError(f"DeleteFaces failed for {collection_id}: {exc}") from exc
        deleted += len(response.get("DeletedFaces") or [])
    return deleted


# ---------------------------------------------------------------------------
# Face crops
# ---------------------------------------------------------------------------


def _s3() -> Any:
    return boto3.client("s3")


def delete_prefix(bucket: str, prefix: str) -> int:
    """Delete every object under *prefix*. Returns the count.

    Guarded against an empty or suspiciously short prefix, because the failure mode
    of getting this wrong is deleting a tenant's media rather than one person's
    crops. A prefix must name a tenant AND an entity to be accepted.
    """
    if not bucket:
        return 0
    if not prefix or prefix.count("/") < 2:
        raise ErasureStepError(
            f"refusing to delete prefix {prefix!r}: an erasure prefix must be scoped "
            "to a tenant and an entity"
        )

    paginator = _s3().get_paginator("list_objects_v2")
    deleted = 0
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        keys = [{"Key": obj["Key"]} for obj in page.get("Contents", [])]
        if not keys:
            continue
        for start in range(0, len(keys), 1000):  # DeleteObjects caps at 1000
            response = _s3().delete_objects(
                Bucket=bucket, Delete={"Objects": keys[start : start + 1000], "Quiet": True}
            )
            # Quiet mode still lists every key S3 refused. A refused key is a picture of
            # the person that is still there, so the step fails instead of counting it.
            errors = response.get("Errors") or []
            if errors:
                first = errors[0]
                raise ErasureStepError(
                    f"{len(errors)} object(s) under {prefix!r} were not deleted "
                    f"({first.get('Code')}: {first.get('Key')})"
                )
        deleted += len(keys)
    return deleted


# ---------------------------------------------------------------------------
# Signed cross-service calls
# ---------------------------------------------------------------------------


def _signed_request(method: str, url: str, tenant_id: str, body: dict | None) -> Any:
    from botocore.awsrequest import AWSRequest
    from botocore.session import Session as BotocoreSession

    from shared_utilities.service_signing import sign_platform_request

    payload = json.dumps(body).encode() if body is not None else None
    headers = {
        "Content-Type": "application/json",
        "X-Tenant-ID": tenant_id,
        "X-Source-Service": SOURCE_SERVICE,
    }
    aws_request = AWSRequest(method=method, url=url, headers=headers, data=payload)
    credentials = BotocoreSession().get_credentials()
    if credentials is None:
        raise ErasureStepError("no AWS credentials available for SigV4 signing")
    sign_platform_request(
        aws_request,
        credentials=credentials.get_frozen_credentials(),
        region=os.environ.get("AWS_REGION", "us-east-1"),
    )

    request = urllib.request.Request(  # noqa: S310  # nosec B310
        url, data=payload, headers=dict(aws_request.headers), method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:  # noqa: S310  # nosec B310
            raw = response.read().decode()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            # The thing being erased is not there. That is the target state.
            return None
        raise ErasureStepError(f"{method} {url} failed: HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise ErasureStepError(f"{method} {url} failed: {exc}") from exc


def redact_segment_lane(
    tenant_id: str, asset_id: str, namespace: str, entity_id: str, erasure_id: str
) -> dict[str, Any]:
    """Clear ``personId`` from one lane on one asset, across every version.

    Goes through the Asset Service's redaction route rather than the table, because
    the route is what knows how to touch a committed version without
    desynchronising its counts and hashes — and because the capability boundary is
    the point: this worker's principal holds ``assets.segments:redact`` and nothing
    else does.
    """
    if not ASSETS_API_URL:
        raise ErasureStepError("ASSETS_API_URL is not set")
    url = f"{ASSETS_API_URL.rstrip('/')}/assets/{urllib.parse.quote(asset_id)}/segments/redact"
    result = _signed_request(
        "POST",
        url,
        tenant_id,
        {
            "namespace": namespace,
            "field": "personId",
            "value": entity_id,
            "erasureId": erasure_id,
        },
    )
    if result is None:
        return {"rowsRedacted": 0, "versionsRedacted": 0}
    return result.get("data") or {}


def redact_review_evidence(
    tenant_id: str, asset_id: str, entity_id: str, erasure_id: str
) -> dict[str, Any]:
    """Clear identity evidence from reviews about one asset.

    Routed **per asset** rather than per entity, and that is a deliberate
    consequence of the reviews table having exactly two GSIs — assignee and asset —
    with a documented prohibition on more. The erasure path already enumerates the
    entity's assets from the rollup ledger, so the asset-scoped index is reachable
    and the entity-scoped one it would otherwise want does not need to exist.

    Reviews are not deleted: a resolved decision is an audit record. The payload's
    crops, occurrences and ranked matches are cleared while the decision, the actor
    and the timestamp remain.
    """
    if not REVIEWS_API_URL:
        raise ErasureStepError("REVIEWS_API_URL is not set")
    url = f"{REVIEWS_API_URL.rstrip('/')}/reviews/identity/redact"
    result = _signed_request(
        "POST",
        url,
        tenant_id,
        {"assetId": asset_id, "entityId": entity_id, "erasureId": erasure_id},
    )
    if result is None:
        return {"reviewsRedacted": 0, "reviewsCancelled": 0}
    return result.get("data") or {}


# ---------------------------------------------------------------------------
# Projection verification (inside the VPC)
# ---------------------------------------------------------------------------

_VERIFIER_ENV = "ENTITY_PROJECTION_VERIFY_FUNCTION_NAME"
_lambda: Any = None


def projections_pending(tenant_id: str, entity_id: str) -> list[str]:
    """The projection sinks that still hold something for this entity.

    Invokes the projection verifier synchronously: this worker runs outside the VPC and
    cannot read OpenSearch or Neptune. **Fails closed.** A verifier that is not
    configured, cannot be invoked, or returns an error is an ``ErasureStepError``, never
    "nothing pending": the answer gates the deletion of ``CORE``, and an
    unverified purge is exactly what the step exists to prevent. The job stays
    ``purging`` and is retried.
    """
    global _lambda  # noqa: PLW0603
    name = os.environ.get(_VERIFIER_ENV, "")
    if not name:
        raise ErasureStepError(f"{_VERIFIER_ENV} is not set; projections cannot be verified")
    try:
        _lambda = _lambda or boto3.client("lambda")
        response = _lambda.invoke(
            FunctionName=name,
            InvocationType="RequestResponse",
            Payload=json.dumps({"tenantId": tenant_id, "entityId": entity_id}).encode(),
        )
        payload = json.loads(response["Payload"].read() or b"{}")
    except Exception as exc:  # noqa: BLE001 - reported as one step failure
        raise ErasureStepError(f"projection verification failed: {type(exc).__name__}") from exc
    if response.get("FunctionError") or not isinstance(payload, dict) or "pending" not in payload:
        raise ErasureStepError("projection verifier returned an error")
    return [str(sink) for sink in payload["pending"]]
