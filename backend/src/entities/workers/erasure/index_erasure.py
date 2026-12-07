"""Index erasure — remove one face index and every vector in it.

Runs in the identity erasure Lambda (the only principal with ``DeleteCollection`` on a
tenant collection), triggered by ``FaceIndexErasureRequested`` from the platform route or
by ``TenantDeletionRequested`` from the tenants domain's cascade. Two things make this a
JOB rather than a step:

**It is paged and checkpointed.** A collection holds up to 32 faces per identity and any
number of identities. The walk is ``FACEMEMBER#`` rows of the collection, one page at
a time, and the ``FACEINDEXERASED#`` record carries the continuation token — so a resumed
invocation continues from the page it stopped on rather than re-walking from the start.
When the remaining Lambda budget runs low the job re-invokes itself with the same
event and returns; the checkpoint is what makes that safe.

**It clears identities without deleting them.** Each identity keeps its entity row, its
name, its relationships — it simply has no stored vector, which is the same state a
deployment with enrollment off is always in. Only the biometric material and the index
go. (Per-entity erasure, the other entry point in this Lambda, is the one that removes
the person.)

Order, and why: vectors + rows per identity (paged) → ``DeleteCollection`` → deregister
from the runtime registry → delete the registry row (which gives the cap slot back) →
mark complete. The registry row is deleted LAST so the platform status route can keep
resolving the slug until the job is provably done, and so a crash between
``DeleteCollection`` and the row delete leaves a row that says ``erasing`` (retry
finishes it) rather than a collection nobody can find.

"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain.face_collection import build_tenant_collection_id
from infra.identity_repository import IdentityRepository

try:  # Lambda runtime: the handler's directory is the import root
    import clients
except ModuleNotFoundError:  # tests import as a package
    from workers.erasure import clients

logger = Logger(child=True)

_identity = IdentityRepository()

#: Profiles per page. Each identity costs one ``DeleteFaces`` (≤32 ids) plus a
#: batch of row deletes; fifty keeps a page well under a minute.
PAGE_SIZE = 50

#: Re-invoke rather than start another page below this. A page can take tens of
#: seconds on a busy tenant, and a checkpoint written after a partial page is still a
#: correct checkpoint — but a Lambda killed mid-``DeleteFaces`` leaves vectors the
#: next pass has to rediscover, so stopping early is the cheaper failure.
MIN_REMAINING_MS = 30_000

STATUS_RUNNING = "running"
STATUS_COMPLETED = "completed"


def erase_index(
    tenant_id: str,
    collection_id: str,
    requested_by: dict[str, str],
    *,
    remaining_ms: Callable[[], int] | None = None,
    reinvoke_event: dict[str, Any] | None = None,
    allow_default: bool = False,
) -> dict[str, Any]:
    """Erase one index. Idempotent and resumable; returns the checkpoint record.

    Args:
        remaining_ms: Returns the Lambda's remaining budget in ms; ``None`` disables
            the self-re-invoke (tests, or a caller that will loop itself).
        reinvoke_event: The event to send to ourselves when the budget runs low.
        allow_default: Only the tenant-deletion path passes ``True``. The platform
            route refuses the default index; this is the belt to that brace.
    """
    record = _identity.get_face_index_erasure_record(tenant_id, collection_id)
    if record is not None and record.get("status") == STATUS_COMPLETED:
        logger.info(
            "Index erasure already complete; returning the existing record",
            extra={"collection_id": collection_id},
        )
        return record

    row = _identity.get_collection(tenant_id, collection_id)
    default_id = _default_collection_id(tenant_id)
    is_default = collection_id == default_id or bool(row and row.get("is_default"))
    if is_default and not allow_default:
        raise ValueError(
            f"{collection_id} is the tenant's default index; it is erased only as part "
            "of tenant deletion"
        )

    counts: dict[str, int] = dict((record or {}).get("step_counts") or {})
    start_key: dict[str, Any] | None = (record or {}).get("start_key") or None
    record = _identity.put_face_index_erasure_record(
        tenant_id,
        collection_id,
        requested_by=requested_by,
        status=STATUS_RUNNING,
        step_counts=counts,
        start_key=start_key,
    )

    # ── 1. Identities, one page at a time ──
    while True:
        if remaining_ms is not None and remaining_ms() < MIN_REMAINING_MS:
            _reinvoke(reinvoke_event)
            logger.info(
                "Index erasure yielding on Lambda budget; re-invoked with checkpoint",
                extra={"collection_id": collection_id, "counts": counts},
            )
            return record

        profiles, next_key = _identity.page_profiles_by_collection(
            tenant_id, collection_id, start_key=start_key, limit=PAGE_SIZE
        )
        for profile in profiles:
            entity_id = str(profile.get("entity_id") or "")
            if not entity_id:
                continue
            faces = _identity.list_faces(tenant_id, entity_id, include_deactivated=True)
            face_ids = [
                str(f["rekognition_face_id"])
                for f in faces
                if f.get("status") == "active" and f.get("rekognition_face_id")
            ]
            counts["vectors_deleted"] = counts.get("vectors_deleted", 0) + clients.delete_faces(
                collection_id, face_ids
            )
            counts["face_rows_deleted"] = counts.get(
                "face_rows_deleted", 0
            ) + _identity.delete_face_rows(tenant_id, entity_id)
            counts["identities_cleared"] = counts.get("identities_cleared", 0) + 1

        start_key = next_key
        record = _identity.put_face_index_erasure_record(
            tenant_id,
            collection_id,
            requested_by=requested_by,
            status=STATUS_RUNNING,
            step_counts=counts,
            start_key=start_key,
            clear_start_key=start_key is None,
        )
        if not next_key:
            break

    # ── 2. The collection itself ──
    if not counts.get("collection_deleted"):
        counts["collection_deleted"] = 1 if _delete_collection(collection_id) else 0
        record = _identity.put_face_index_erasure_record(
            tenant_id,
            collection_id,
            requested_by=requested_by,
            status=STATUS_RUNNING,
            step_counts=counts,
            clear_start_key=True,
        )

    # ── 3. Teardown registration ──
    _deregister(tenant_id, collection_id)

    # ── 4. Registry row + cap slot; routes were cleared by the requester, clear again
    #       in case this is the tenant-deletion path, which did not go through the route.
    _identity.clear_type_routes_for(tenant_id, collection_id)
    if _identity.get_collection(tenant_id, collection_id) is not None:
        if is_default:
            _identity.delete_default_collection_row(tenant_id, collection_id)
        else:
            _identity.delete_collection_row(
                tenant_id, collection_id, default_collection_id=default_id
            )
    counts["registry_row_deleted"] = 1

    record = _identity.put_face_index_erasure_record(
        tenant_id,
        collection_id,
        requested_by=requested_by,
        status=STATUS_COMPLETED,
        step_counts=counts,
        clear_start_key=True,
    )
    logger.info("Index erasure complete", extra={"collection_id": collection_id, "counts": counts})
    return record


def erase_every_index(tenant_id: str, requested_by: dict[str, str]) -> list[dict[str, Any]]:
    """Tenant deletion: erase every index the tenant has, custom ones first, default last.

    Custom first because ``delete_collection_row`` gives the cap slot back on the
    DEFAULT row — deleting the default first would make that a conditional-check
    failure on a row that no longer exists.
    """
    rows = _identity.list_collections(tenant_id)
    ordered = sorted(rows, key=lambda r: bool(r.get("is_default")))  # customs (False) first
    records: list[dict[str, Any]] = []
    for row in ordered:
        records.append(
            erase_index(
                tenant_id,
                str(row["collection_id"]),
                requested_by,
                allow_default=bool(row.get("is_default")),
            )
        )
    return records


# ---------------------------------------------------------------------------
# AWS edges
# ---------------------------------------------------------------------------


def _delete_collection(collection_id: str) -> bool:
    """``DeleteCollection``; an already-missing collection is success."""
    try:
        clients._rekognition().delete_collection(CollectionId=collection_id)
        return True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ResourceNotFoundException":
            logger.info("Collection already absent", extra={"collection_id": collection_id})
            return False
        raise clients.ErasureStepError(
            f"DeleteCollection failed for {collection_id}: {exc}"
        ) from exc


def _deregister(tenant_id: str, collection_id: str) -> None:
    table_name = os.environ.get("ENTITIES_CONTROL_TABLE_NAME", "")
    if not table_name:
        return
    try:
        from shared_utilities.runtime_registry import (  # noqa: PLC0415
            ResourceType,
            RuntimeResourceRegistry,
        )

        RuntimeResourceRegistry(table_name=table_name).deregister(
            tenant_id=tenant_id,
            service="entities",
            resource_type=ResourceType.REKOGNITION_COLLECTION,
            physical_id=collection_id,
        )
    except Exception:  # noqa: BLE001 — the collection is gone; a stale registry row is a failed sweep entry, not a leak
        logger.exception(
            "Could not deregister the erased face collection",
            extra={"collection_id": collection_id},
        )


def _reinvoke(event: dict[str, Any] | None) -> None:
    if not event:
        return
    function_name = os.environ.get("AWS_LAMBDA_FUNCTION_NAME", "")
    if not function_name:
        return
    boto3.client("lambda").invoke(
        FunctionName=function_name,
        InvocationType="Event",
        Payload=json.dumps(event).encode("utf-8"),
    )


def _default_collection_id(tenant_id: str) -> str:
    return build_tenant_collection_id(
        os.environ.get("RESOURCE_PREFIX", ""), os.environ.get("ENVIRONMENT", ""), tenant_id
    )


__all__ = ["MIN_REMAINING_MS", "PAGE_SIZE", "erase_every_index", "erase_index"]
