"""The tenant's face-cluster registry collection (person-faces).

One Rekognition collection per tenant, ``{prefix}-{env}-fc-{slug}-{hash8}``, holding the
vectors of UNNAMED faces only. It is not a face index: it is never written to
``FACECOLLECTION#``, so ``identify``, the face-index routes and the provisioning sweep
never see it, and it is never enrolled into.

Created lazily on the first ``persistent`` resolve, under a claim row
``FACECLUSTERCOLL#registry`` (120 s claim lease, the ``face_index_provisioner`` pattern):
claim, ``CreateCollection``, register it in the runtime-resource registry (AGENTS.md
backend rule 17), then activate the row. Deleted (and deregistered) only by the erasure
worker on the face purge and on tenant erasure (:func:`delete_collection`).
"""

from __future__ import annotations

import logging
import os
import time
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import boto3
from botocore.exceptions import ClientError
from domain.face_collection import CLAIM_LEASE_SECONDS, build_cluster_collection_id

from shared_utilities import entity_keys as ek

from . import identity_keys as keys
from .rekognition import RekognitionClient, environment, resource_prefix

logger = logging.getLogger(__name__)

ACTIVE = "active"
PROVISIONING = "provisioning"
DELETED = "deleted"

#: How long a caller waits for another caller's provisioning to finish.
_AWAIT_SECONDS = 20.0
_AWAIT_POLL_SECONDS = 0.5

_resource: Any = None
_rekognition = RekognitionClient()
_sleep = time.sleep
_clock = time.monotonic


class RegistryCollectionBusy(RuntimeError):
    """Another caller is creating the collection and did not finish in time."""


def _control() -> Any:
    global _resource  # noqa: PLW0603
    if _resource is None:
        _resource = boto3.resource("dynamodb")
    return _resource.Table(ek.control_table_name())


def _key(tenant_id: str) -> dict[str, str]:
    return {"PK": ek.tenant_pk(tenant_id), "SK": keys.face_cluster_coll_sk()}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def collection_id_for(tenant_id: str) -> str:
    return build_cluster_collection_id(resource_prefix(), environment(), tenant_id)


def get_row(tenant_id: str) -> dict[str, Any] | None:
    return _control().get_item(Key=_key(tenant_id), ConsistentRead=True).get("Item")


def active_collection(tenant_id: str) -> str:
    """The active registry collection id, or ``""`` (nothing created yet)."""
    row = get_row(tenant_id) or {}
    return str(row.get("collection_id") or "") if row.get("status") == ACTIVE else ""


def _claim(tenant_id: str, collection_id: str) -> str | None:
    """Claim the row as ``provisioning`` (fresh, deleted, or a stale claim). Token or None."""
    token = uuid.uuid4().hex
    now_epoch = Decimal(str(round(time.time(), 3)))
    stale = Decimal(str(round(time.time() - CLAIM_LEASE_SECONDS, 3)))
    try:
        _control().put_item(
            Item={
                **_key(tenant_id),
                "item_type": "face_cluster_collection",
                "tenant_id": tenant_id,
                "collection_id": collection_id,
                "status": PROVISIONING,
                "claim_token": token,
                "claimed_at_epoch": now_epoch,
                "updated_at": _now(),
            },
            ConditionExpression=(
                "attribute_not_exists(SK) OR #s = :deleted "
                "OR (#s = :prov AND claimed_at_epoch < :stale)"
            ),
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":deleted": DELETED,
                ":prov": PROVISIONING,
                ":stale": stale,
            },
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return None
        raise
    return token


def _register(tenant_id: str, collection_id: str, arn: str) -> None:
    """Record the collection for teardown. Best effort: logged at ERROR, never raised."""
    table_name = os.environ.get("ENTITIES_CONTROL_TABLE_NAME", "")
    if not table_name:
        logger.error("No control table configured; face-cluster collection not registered")
        return
    try:
        from shared_utilities.runtime_registry import (  # noqa: PLC0415
            ResourceType,
            RuntimeResourceRegistry,
        )

        RuntimeResourceRegistry(table_name=table_name).register(
            tenant_id=tenant_id,
            service="entities",
            resource_type=ResourceType.REKOGNITION_COLLECTION,
            physical_id=collection_id,
            arn=arn,
            parent_entity_id="face-cluster-registry",
            extra={"scope": "face_cluster_registry"},
        )
    except Exception:  # noqa: BLE001 — registration must never fail the request
        logger.exception(
            "Could not register the face-cluster collection for teardown",
            extra={"collection_id": collection_id, "tenant_id": tenant_id},
        )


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
    except Exception:  # noqa: BLE001
        logger.exception(
            "Could not deregister the face-cluster collection",
            extra={"collection_id": collection_id, "tenant_id": tenant_id},
        )


def ensure_collection(tenant_id: str) -> str:
    """The tenant's active registry collection id, creating it when needed.

    Raises:
        RegistryCollectionBusy: another caller holds a fresh claim and did not activate
            the row within the wait.
    """
    row = get_row(tenant_id) or {}
    if row.get("status") == ACTIVE and row.get("collection_id"):
        return str(row["collection_id"])
    collection_id = collection_id_for(tenant_id)
    token = _claim(tenant_id, collection_id)
    if token is None:
        deadline = _clock() + _AWAIT_SECONDS
        while _clock() < deadline:
            _sleep(_AWAIT_POLL_SECONDS)
            current = get_row(tenant_id) or {}
            if current.get("status") == ACTIVE and current.get("collection_id"):
                return str(current["collection_id"])
        raise RegistryCollectionBusy("the face-cluster collection is being created; retry")
    created = _rekognition.create_collection(collection_id)
    arn = str(created.get("arn") or "")
    _register(tenant_id, collection_id, arn)
    _control().update_item(
        Key=_key(tenant_id),
        UpdateExpression=(
            "SET #s = :active, arn = :arn, face_model_version = :model, activated_at = :now, "
            "updated_at = :now REMOVE claim_token, claimed_at_epoch"
        ),
        ConditionExpression="claim_token = :token",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={
            ":active": ACTIVE,
            ":arn": arn,
            ":model": str(created.get("face_model_version") or ""),
            ":now": _now(),
            ":token": token,
        },
    )
    logger.info(
        "Created the tenant face-cluster registry collection",
        extra={"tenant_id": tenant_id, "collection_id": collection_id},
    )
    return collection_id


def delete_collection(tenant_id: str, rekognition: Any = None) -> bool:
    """Delete the registry collection, deregister it and mark the row ``deleted``.

    The erasure worker's call (face purge and tenant erasure); its role holds
    ``DeleteCollection`` on ``…-fc-*``. A missing collection is success. Returns whether
    a collection existed. The row is kept as ``deleted`` (a later resolve may re-create).
    """
    row = get_row(tenant_id) or {}
    collection_id = str(row.get("collection_id") or "") or collection_id_for(tenant_id)
    client = rekognition or _rekognition
    existed = client.delete_collection(collection_id)
    _deregister(tenant_id, collection_id)
    if row:
        _control().update_item(
            Key=_key(tenant_id),
            UpdateExpression="SET #s = :deleted, deleted_at = :now, updated_at = :now",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":deleted": DELETED, ":now": _now()},
        )
    return existed
