"""Reads and writes the identity items — faces, rollups, the ledger, constraints.

Separate from ``EntityRepository`` because the two answer different questions and
the entity repository is already 950 lines. Same table, same tenant partition, and
the key layout is in ``identity_keys``.

Two design properties are enforced here rather than documented and hoped for:

- **Face attachment is transactional.** ``IndexFaces`` returns a face id, and the
  ``FACE#`` row plus the ``face_count`` increment are written together keyed to
  it. A successful ``IndexFaces`` whose write fails leaves a vector with no row,
  which the sweeper reconciles; a row with no vector would be worse, because
  erasure enumerates rows to decide what to delete.
- **The aggregate is a FOLD over the ledger, written conditionally.** Two workers
  folding the same aggregate concurrently would otherwise both write a total
  computed from a partial read. The loser's conditional write fails on a
  ``contributions_hash`` mismatch and it re-folds.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError
from domain.activity import ROLE_MIRROR, ActivityContext
from domain.write_errors import ConditionFailed
from infra.entity_writes import (
    LIVE,
    REMOVABLE,
    EntityWrite,
    activity_item,
    idempotency_items,
    lifecycle_check_item,
    lifecycle_error,
    mark_idempotency_committed,
    run_copy_item,
    transact,
)

from shared_utilities import entity_keys as ek

from . import identity_keys as keys

_resource: Any = None

#: Orphan reason for a vector whose face row was deactivated. Unlike an attach in
#: flight, nothing will claim it again, so the sweeper deletes it without grace.
ORPHAN_REASON_DEACTIVATED = "deactivated"

#: Why an entity is being purged. An enum, because the tombstone must
#: stay free of anything a person wrote.
PURGE_REASON_TRASH_EXPIRED = "trash_expired"
PURGE_REASON_PERMANENT_DELETE = "permanent_delete"
PURGE_REASON_EMPTY_TRASH = "empty_trash"
PURGE_REASON_ERASURE = "erasure"
PURGE_REASONS = frozenset(
    {
        PURGE_REASON_TRASH_EXPIRED,
        PURGE_REASON_PERMANENT_DELETE,
        PURGE_REASON_EMPTY_TRASH,
        PURGE_REASON_ERASURE,
    }
)

#: How long a running purge holds its job before the resumer may take it over.
PURGE_LEASE_SECONDS = 900
_dynamodb_client: Any = None

#: Position of the entity lifecycle check in the face-attach transaction.
_FACE_LIFECYCLE_INDEX = 5


def _dynamodb() -> Any:
    global _resource  # noqa: PLW0603
    if _resource is None:
        _resource = boto3.resource("dynamodb")
    return _resource


def _table() -> Any:
    """``entities-data``: rows that live and die with one entity (or one asset)."""
    return _dynamodb().Table(ek.data_table_name())


def _control() -> Any:
    """``entities-control``: tenant- and system-lifetime rows (tenant-rooted keys)."""
    return _dynamodb().Table(ek.control_table_name())


def _client() -> Any:
    """A cached **plain** DynamoDB client for the hand-marshalled transact calls.

    NOT ``_table().meta.client``. The resource's client carries boto3's high-level
    type-transform handler on ``before-parameter-build.dynamodb``, so values this module
    has already serialized with :func:`_marshal` get serialized a SECOND time:
    ``{"N": "1"}`` becomes ``{"M": {"N": {"S": "1"}}}``. Every ``Put`` still succeeds —
    a map is a legal attribute value — so the damage shows up only where the expression
    demands a number:

        Invalid UpdateExpression: Incorrect operand type for operator or function;
        operator: ADD, operand type: MAP

    On a deployment, every one of 32 face attachments failed with 400 while
    ``face-resolve`` logged only "face attachment failed; the identity is still minted and
    named, it simply has no stored vector" — so the run reported success, the tenant
    collection stayed empty, and match-before-mint could never reuse an identity.

    ``entities/infra/repositories.py`` documents this same trap and takes this same
    precaution; this module was written against the resource client and did not.
    """
    global _dynamodb_client  # noqa: PLW0603
    if _dynamodb_client is None:
        _dynamodb_client = boto3.client("dynamodb")
    return _dynamodb_client


def _pk(tenant_id: str) -> str:
    return f"TENANT#{tenant_id}"


def _transact_write(items: list[dict[str, Any]], subject: str = "") -> None:
    """``TransactWriteItems`` through the shared precheck and conflict retry."""
    transact(items, subject, client=_client())


def _run_items(tenant_id: str, entity_id: str, ctx: ActivityContext) -> list[dict[str, Any]]:
    """The ``RUN#{batchId}`` copy for a write made inside a batch, else nothing."""
    item = run_copy_item(tenant_id, entity_id, ctx)
    return [item] if item else []


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _num(value: Any) -> int:
    """DynamoDB round-trips numbers as ``Decimal``; the callers want ints."""
    if isinstance(value, Decimal):
        return int(value)
    return int(value or 0)


class FaceIndexConflictError(RuntimeError):
    """A custom index with this slug already exists in the tenant."""

    def __init__(self, index_slug: str):
        self.index_slug = index_slug
        super().__init__(f"a face index with slug {index_slug!r} already exists")


class FaceIndexCapError(RuntimeError):
    """The tenant already holds the maximum number of custom indexes."""

    def __init__(self, cap: int):
        self.cap = cap
        super().__init__(
            f"this tenant already holds {cap} custom face indexes; erase one before "
            "creating another"
        )


class HomeIndexMismatchError(RuntimeError):
    """An attach tried to write into an index other than the identity's recorded home."""


class HomeIndexNotActiveError(RuntimeError):
    """The target face index was no longer ``active`` when the attach committed.

    The transaction's collection-row update is conditioned on the status, so an
    attach that read ``active`` before an erasure started cannot land a face row
    on a collection the erasure worker has already paged past.
    """


class StaleAggregateError(RuntimeError):
    """A concurrent worker folded this aggregate first; re-read and re-fold."""


class EvidenceConflictError(RuntimeError):
    """The pointer already binds a DIFFERENT identity in this tenant.

    One pointer, one identity: a second claim is a review question (probably a
    merge candidate), never a silent second row. Carries the holder so the route
    can name it.
    """

    def __init__(self, modality: str, evidence_key: str, holder_entity_id: str):
        self.modality = modality
        self.evidence_key = evidence_key
        self.holder_entity_id = holder_entity_id
        super().__init__(
            f"{modality} evidence {evidence_key!r} already binds entity "
            f"{holder_entity_id!r}; deactivate that binding first if this is a "
            "correction, or open a merge review if the two are the same person"
        )


class IdentityRepository:
    """Identity items: face profiles, rollups, the contribution ledger, constraints."""

    # ------------------------------------------------------------------
    # Face profile + faces
    # ------------------------------------------------------------------

    def get_face_profile(self, tenant_id: str, entity_id: str) -> dict[str, Any] | None:
        response = _table().get_item(
            Key={"PK": ek.entity_pk(tenant_id, entity_id), "SK": ek.FACE_PROFILE}
        )
        return response.get("Item")

    # ------------------------------------------------------------------
    # Face-mint lease — serializes "search, else mint" per tenant
    # ------------------------------------------------------------------

    def acquire_face_mint_lease(
        self, tenant_id: str, *, owner: str, now_epoch: float, lease_seconds: float
    ) -> bool:
        """Take the tenant's face-mint lease if it is free or expired. ``True`` on success.

        One conditional put: absent, or its ``expires_at_epoch`` already past. The
        expiry is how a holder that died mid-section (a Lambda timeout, a crash)
        releases it without anyone cleaning up — the table has no TTL, so the row is
        taken over rather than reaped.
        """
        try:
            _control().put_item(
                Item={
                    "PK": _pk(tenant_id),
                    "SK": keys.face_mint_lease_sk(),
                    "item_type": "face_mint_lease",
                    "tenant_id": tenant_id,
                    "owner": owner,
                    "acquired_at_epoch": Decimal(str(round(now_epoch, 3))),
                    "expires_at_epoch": Decimal(str(round(now_epoch + lease_seconds, 3))),
                },
                ConditionExpression="attribute_not_exists(SK) OR expires_at_epoch < :now",
                ExpressionAttributeValues={":now": Decimal(str(round(now_epoch, 3)))},
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def release_face_mint_lease(self, tenant_id: str, *, owner: str) -> None:
        """Release the lease — only if this caller still holds it.

        Conditional on ``owner``: a holder whose lease expired and was taken over must
        not delete the NEW holder's row on its way out.
        """
        try:
            _control().delete_item(
                Key={"PK": _pk(tenant_id), "SK": keys.face_mint_lease_sk()},
                ConditionExpression="#owner = :owner",
                ExpressionAttributeNames={"#owner": "owner"},
                ExpressionAttributeValues={":owner": owner},
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise

    def list_faces(
        self, tenant_id: str, entity_id: str, *, include_deactivated: bool = False
    ) -> list[dict[str, Any]]:
        """Every face row for an identity.

        ``include_deactivated`` matters for erasure and nowhere else: a
        deactivated face keeps its row (so the record of where a bad face came
        from survives) but its vector was already deleted, and erasure must not
        try to delete it twice.
        """
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(ek.entity_pk(tenant_id, entity_id))
            & Key("SK").begins_with(ek.FACE),
            # FACE# also matches the FACE#PROFILE row.
            "FilterExpression": Attr("item_type").eq("identity_face"),
            "ConsistentRead": True,
        }
        while True:
            response = _table().query(**kwargs)
            items.extend(response.get("Items", []))
            last = response.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        if include_deactivated:
            return items
        return [item for item in items if item.get("status") == "active"]

    # ------------------------------------------------------------------
    # Orphaned vectors — a vector in a tenant collection with no FACE# row
    # ------------------------------------------------------------------

    def registered_face_ids(self, tenant_id: str) -> set[str]:
        """Every Rekognition face id an active face row claims, tenant-wide.

        Read from the ``FACEPTR#`` rows in the control table — one per registered
        vector, written and removed with the face row — so the sweeper's
        reconciliation is one query per tenant rather than one per entity.
        """
        ids: set[str] = set()
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(_pk(tenant_id))
            & Key("SK").begins_with(keys.face_pointer_prefix()),
            "ProjectionExpression": "rekognition_face_id",
        }
        while True:
            response = _control().query(**kwargs)
            ids.update(
                str(i["rekognition_face_id"])
                for i in response.get("Items", [])
                if i.get("rekognition_face_id")
            )
            last = response.get("LastEvaluatedKey")
            if not last:
                return ids
            kwargs["ExclusiveStartKey"] = last

    def registered_faces(
        self, tenant_id: str, pairs: list[tuple[str, str]]
    ) -> set[tuple[str, str]]:
        """Which ``(collection_id, face_id)`` pairs an active face row still claims.

        One ``BatchGetItem`` on the ``FACEPTR#`` rows per 100 pairs. A vector whose
        pointer is gone was deactivated (or never registered) and must not be
        returned as a match, even before the sweeper deletes it.
        """
        wanted = sorted({p for p in pairs if p[0] and p[1]})
        found: set[tuple[str, str]] = set()
        table = _control()
        for start in range(0, len(wanted), 100):
            request: dict[str, Any] = {
                table.name: {
                    "Keys": [
                        {"PK": _pk(tenant_id), "SK": keys.face_pointer_sk(c, f)}
                        for c, f in wanted[start : start + 100]
                    ],
                    "ProjectionExpression": "collection_id, rekognition_face_id",
                }
            }
            while request:
                response = _dynamodb().batch_get_item(RequestItems=request)
                for item in response.get("Responses", {}).get(table.name, []):
                    found.add(
                        (
                            str(item.get("collection_id") or ""),
                            str(item.get("rekognition_face_id") or ""),
                        )
                    )
                request = response.get("UnprocessedKeys") or {}
        return found

    def record_orphan_face(
        self,
        tenant_id: str,
        *,
        collection_id: str,
        face_id: str,
        entity_id: str,
        reason: str,
        first_seen_epoch: float | None = None,
    ) -> bool:
        """Record a vector no row owns. Returns True if newly recorded.

        Conditional on absence so the EARLIEST sighting sticks: the sweeper's grace
        period runs from when the orphan was first known, and a later sighting must
        not restart it.
        """
        now = datetime.now(UTC)
        seen = first_seen_epoch if first_seen_epoch is not None else now.timestamp()
        try:
            _control().put_item(
                Item={
                    "PK": _pk(tenant_id),
                    "SK": keys.orphan_face_sk(collection_id, face_id),
                    "item_type": "orphan_face",
                    "tenant_id": tenant_id,
                    "collection_id": collection_id,
                    "rekognition_face_id": face_id,
                    "entity_id": entity_id,
                    "reason": reason,
                    "first_seen_epoch": Decimal(str(round(seen, 3))),
                    "first_seen_at": datetime.fromtimestamp(seen, UTC).isoformat(),
                },
                ConditionExpression="attribute_not_exists(SK)",
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            return False
        return True

    def list_orphan_faces(
        self, tenant_id: str, *, entity_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Recorded orphans for the tenant, or only those labelled with ``entity_id``."""
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(_pk(tenant_id))
            & Key("SK").begins_with(keys.ORPHANFACE)
        }
        if entity_id is not None:
            kwargs["FilterExpression"] = Attr("entity_id").eq(entity_id)
        while True:
            response = _control().query(**kwargs)
            items.extend(response.get("Items", []))
            last = response.get("LastEvaluatedKey")
            if not last:
                return items
            kwargs["ExclusiveStartKey"] = last

    def delete_orphan_face(self, tenant_id: str, collection_id: str, face_id: str) -> None:
        """Drop an orphan's record — after its vector is gone, or once it is registered."""
        _control().delete_item(
            Key={"PK": _pk(tenant_id), "SK": keys.orphan_face_sk(collection_id, face_id)}
        )

    def face_row_is_active(self, tenant_id: str, entity_id: str, face_id: str) -> bool:
        """Whether an ACTIVE row now claims this vector — the last check before a delete."""
        item = (
            _table()
            .get_item(Key={"PK": ek.entity_pk(tenant_id, entity_id), "SK": ek.face_sk(face_id)})
            .get("Item")
        )
        return bool(item) and item.get("status") == "active"

    def attach_face(
        self,
        tenant_id: str,
        entity_id: str,
        *,
        face_id: str,
        collection_id: str,
        face_model_version: str,
        source_asset_id: str,
        source_representation_id: str,
        frame_time_ms: int,
        bounding_box: dict[str, Any],
        crop_key: str,
        attached_by: dict[str, str],
        authorized_by: dict[str, str],
        ctx: ActivityContext,
        provenance: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Write the face row, bump ``face_count`` and record Activity in one transaction.

        Keyed on the Rekognition face id, so a retry of the same attachment
        converges instead of double-counting.

        There is no per-identity limit on stored faces. The only ceiling is the
        collection's own (Rekognition: 20 million face vectors per collection), which
        ``IndexFaces`` enforces before this is ever reached.

        Every row records **who or what attached it and under which
        authorization** — a review id for a human decision, a policy ref plus run
        id for an unattended one. That record is what makes erasure and any later
        audit tractable, whichever path wrote it.
        """
        if not (authorized_by.get("review_id") or authorized_by.get("policy_ref")):
            raise ValueError(
                "a face attachment must record its authorization: review_id for a "
                "human decision, or policy_ref + run_id for an unattended one"
            )

        now = _now()
        face_item = {
            "PK": ek.entity_pk(tenant_id, entity_id),
            "SK": ek.face_sk(face_id),
            "item_type": "identity_face",
            "tenant_id": tenant_id,
            "entity_id": entity_id,
            "rekognition_face_id": face_id,
            # Recorded per vector. The profile is the
            # authoritative home; this is what lets a row be attributed without a
            # second read, and what an audit of "which index held this" reads.
            "collection_id": collection_id,
            "indexed_at": now,
            "source_asset_id": source_asset_id,
            "source_representation_id": source_representation_id,
            "frame_time_ms": frame_time_ms,
            "bounding_box": bounding_box,
            "crop_key": crop_key,
            "face_model_version": face_model_version,
            "status": "active",
            "attached_by": attached_by,
            "authorized_by": authorized_by,
        }
        if provenance:
            # person-faces why this face was enrolled (card, review or voice) and,
            # for a registry enrollment, which global face's crop it is.
            face_item["provenance"] = {k: v for k, v in provenance.items() if v}

        try:
            _transact_write(
                [
                    {
                        "Put": {
                            "TableName": _table().name,
                            "Item": _marshal(face_item),
                            # Idempotent: a retry of the same face id is a no-op rather
                            # than a second increment.
                            "ConditionExpression": "attribute_not_exists(SK)",
                        }
                    },
                    {
                        "Update": {
                            "TableName": _table().name,
                            "Key": _marshal(
                                {"PK": ek.entity_pk(tenant_id, entity_id), "SK": ek.FACE_PROFILE}
                            ),
                            "UpdateExpression": (
                                "SET item_type = :t, tenant_id = :tid, entity_id = :eid, "
                                "collection_id = :cid, updated_at = :now "
                                "ADD face_count :one"
                            ),
                            # The home index is STICKY: the first
                            # attach records it, every later attach must agree. A person
                            # split across two indexes is a person one search misses.
                            "ConditionExpression": (
                                "attribute_not_exists(collection_id) OR collection_id = :cid"
                            ),
                            "ExpressionAttributeValues": _marshal(
                                {
                                    ":t": "face_profile",
                                    ":tid": tenant_id,
                                    ":eid": entity_id,
                                    ":cid": collection_id,
                                    ":now": now,
                                    ":one": 1,
                                }
                            ),
                        }
                    },
                    {
                        # The index's own live-vector count, kept in the same
                        # transaction so the management surface and the erasure
                        # confirmation read a number that is true.
                        "Update": {
                            "TableName": _control().name,
                            "Key": _marshal(
                                {
                                    "PK": _pk(tenant_id),
                                    "SK": keys.face_collection_sk(collection_id),
                                }
                            ),
                            "UpdateExpression": "ADD face_count :one SET updated_at = :now",
                            # The fence against a mid-erasure attach is THIS
                            # condition, not the status read the route did earlier. An
                            # erasing/erased collection refuses the vector's row so no
                            # face row survives the collection it points at.
                            "ConditionExpression": "attribute_exists(SK) AND #s = :active",
                            "ExpressionAttributeNames": {"#s": "status"},
                            "ExpressionAttributeValues": _marshal(
                                {":one": 1, ":now": now, ":active": "active"}
                            ),
                        }
                    },
                    {
                        "Put": {
                            "TableName": _control().name,
                            "Item": _marshal(
                                _face_pointer_item(tenant_id, collection_id, face_id, entity_id)
                            ),
                        }
                    },
                    {
                        "Put": {
                            "TableName": _control().name,
                            "Item": _marshal(
                                _face_member_item(tenant_id, collection_id, entity_id)
                            ),
                        }
                    },
                    # The entity must still be live, and the attachment is Activity.
                    lifecycle_check_item(tenant_id, entity_id),
                    activity_item(
                        ctx,
                        tenant_id,
                        entity_id,
                        "face.attached",
                        related=[{"kind": "asset", "id": source_asset_id, "role": "source"}],
                        details={"faceId": face_id, "collectionId": collection_id},
                    )[0],
                ],
                entity_id,
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "TransactionCanceledException":
                raise
            reasons = exc.response.get("CancellationReasons") or []
            codes = [str(r.get("Code") or "") for r in reasons]
            if (
                len(codes) > _FACE_LIFECYCLE_INDEX
                and codes[_FACE_LIFECYCLE_INDEX] == "ConditionalCheckFailed"
            ):
                raise lifecycle_error(tenant_id, entity_id, reasons[_FACE_LIFECYCLE_INDEX]) from exc
            if codes and codes[0] == "ConditionalCheckFailed":
                # The face row already exists. IndexFaces returns the SAME FaceId when
                # the same image is indexed into the same collection under the same
                # ExternalImageId, so this is a repeat of an attachment that already
                # happened — the convergence this row's key exists to provide. Return
                # the stored row instead of failing: failing it made every re-run of a
                # pipeline 409 on every reused identity AND report that identity's own
                # registered vector as an orphan (observed on a dev environment, every reuse, every
                # run). The row is keyed on (entity, face id), so an existing row here is
                # necessarily this entity's; nothing is counted twice.
                existing = (
                    _table()
                    .get_item(
                        Key={"PK": ek.entity_pk(tenant_id, entity_id), "SK": ek.face_sk(face_id)}
                    )
                    .get("Item")
                )
                if existing is not None:
                    return existing
            if len(codes) >= 2 and codes[1] == "ConditionalCheckFailed":
                raise HomeIndexMismatchError(
                    f"identity {entity_id} is homed in a different face index than "
                    f"{collection_id}; an identity's vectors live in exactly one index"
                ) from exc
            if len(codes) >= 3 and codes[2] == "ConditionalCheckFailed":
                raise HomeIndexNotActiveError(
                    f"face index {collection_id} is no longer active (erasing or erased); "
                    "the attach was refused so no face row outlives its collection"
                ) from exc
            raise
        return face_item

    def deactivate_face(
        self, tenant_id: str, entity_id: str, face_id: str, *, ctx: ActivityContext
    ) -> bool:
        """Retract a bad face without losing the record of where it came from.

        The row stays with ``status: deactivated`` — "this crop was attached by that
        reviewer under that review" remains true and auditable. ``face_count``
        decrements on the profile AND on the index row so both caps reflect live
        vectors. Returns ``False`` when there is no active face with this id.

        The vector itself is removed by the identity sweeper, the only role that
        holds ``DeleteFaces``: this transaction deletes the face pointer (so
        ``/entities/identify`` stops returning the vector at once) and records the
        vector as an orphan with reason ``deactivated``, which the sweeper deletes
        without the attach grace period.
        """
        profile = self.get_face_profile(tenant_id, entity_id) or {}
        collection_id = str(profile.get("collection_id") or "")
        items: list[dict[str, Any]] = [
            {
                "Update": {
                    "TableName": _table().name,
                    "Key": _marshal(
                        {"PK": ek.entity_pk(tenant_id, entity_id), "SK": ek.face_sk(face_id)}
                    ),
                    "UpdateExpression": "SET #s = :d, deactivated_at = :now",
                    "ConditionExpression": "#s = :active",
                    "ExpressionAttributeNames": {"#s": "status"},
                    "ExpressionAttributeValues": _marshal(
                        {":d": "deactivated", ":active": "active", ":now": _now()}
                    ),
                }
            },
            {
                "Update": {
                    "TableName": _table().name,
                    "Key": _marshal(
                        {"PK": ek.entity_pk(tenant_id, entity_id), "SK": ek.FACE_PROFILE}
                    ),
                    "UpdateExpression": "ADD face_count :minus SET updated_at = :now",
                    "ExpressionAttributeValues": _marshal({":minus": -1, ":now": _now()}),
                }
            },
        ]
        if collection_id:
            items.append(_collection_face_count_item(tenant_id, collection_id, -1))
            items.append(
                {
                    "Delete": {
                        "TableName": _control().name,
                        "Key": _marshal(
                            {
                                "PK": _pk(tenant_id),
                                "SK": keys.face_pointer_sk(collection_id, face_id),
                            }
                        ),
                    }
                }
            )
        if collection_id:
            seen = datetime.now(UTC)
            items.append(
                {
                    "Put": {
                        "TableName": _control().name,
                        "Item": _marshal(
                            {
                                "PK": _pk(tenant_id),
                                "SK": keys.orphan_face_sk(collection_id, face_id),
                                "item_type": "orphan_face",
                                "tenant_id": tenant_id,
                                "collection_id": collection_id,
                                "rekognition_face_id": face_id,
                                "entity_id": entity_id,
                                "reason": ORPHAN_REASON_DEACTIVATED,
                                "first_seen_epoch": Decimal(str(round(seen.timestamp(), 3))),
                                "first_seen_at": seen.isoformat(),
                            }
                        ),
                    }
                }
            )
        items.append(lifecycle_check_item(tenant_id, entity_id))
        items.append(
            activity_item(ctx, tenant_id, entity_id, "face.removed", details={"faceId": face_id})[0]
        )
        try:
            _transact_write(items, entity_id)
        except ClientError as exc:
            reasons = exc.response.get("CancellationReasons") or []
            if reasons and reasons[0].get("Code") == "ConditionalCheckFailed":
                return False  # no active face row with this id
            lifecycle = len(items) - 2
            if (
                len(reasons) > lifecycle
                and reasons[lifecycle].get("Code") == "ConditionalCheckFailed"
            ):
                raise lifecycle_error(tenant_id, entity_id, reasons[lifecycle]) from exc
            raise
        return True

    def put_face_crop_pending(
        self, tenant_id: str, entity_id: str, face_id: str, *, crop_key: str
    ) -> None:
        """Record a crop the retention sweeper owes a delete (``FACECROPPENDING#``)."""
        _control().put_item(
            Item={
                "PK": _pk(tenant_id),
                "SK": keys.face_crop_pending_sk(entity_id, face_id),
                "item_type": "face_crop_pending",
                "tenant_id": tenant_id,
                "entity_id": entity_id,
                "rekognition_face_id": face_id,
                "crop_key": crop_key,
                "created_at": _now(),
            }
        )

    def list_face_crop_pending(self, tenant_id: str) -> list[dict[str, Any]]:
        """Every crop delete the retention sweeper still owes the tenant."""
        rows: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(_pk(tenant_id))
            & Key("SK").begins_with(keys.FACECROPPENDING),
            "ConsistentRead": True,
        }
        while True:
            response = _control().query(**kwargs)
            rows.extend(response.get("Items", []))
            last = response.get("LastEvaluatedKey")
            if not last:
                return rows
            kwargs["ExclusiveStartKey"] = last

    def delete_face_crop_pending(self, tenant_id: str, entity_id: str, face_id: str) -> None:
        _control().delete_item(
            Key={"PK": _pk(tenant_id), "SK": keys.face_crop_pending_sk(entity_id, face_id)}
        )

    def delete_face_rows(self, tenant_id: str, entity_id: str) -> int:
        """Delete every face row for an identity (erasure only). Returns the count.

        Also gives the ACTIVE rows back to the home index's ``face_count`` — the
        deactivated ones were already subtracted when they were deactivated.
        """
        rows = self.list_faces(tenant_id, entity_id, include_deactivated=True)
        profile = self.get_face_profile(tenant_id, entity_id) or {}
        collection_id = str(profile.get("collection_id") or "")
        live = sum(1 for row in rows if row.get("status") == "active")
        with _table().batch_writer() as batch:
            for row in rows:
                batch.delete_item(Key={"PK": row["PK"], "SK": row["SK"]})
            batch.delete_item(Key={"PK": ek.entity_pk(tenant_id, entity_id), "SK": ek.FACE_PROFILE})
        with _control().batch_writer() as batch:
            for row in rows:
                cid = str(row.get("collection_id") or collection_id)
                fid = str(row.get("rekognition_face_id") or "")
                if cid and fid:
                    batch.delete_item(
                        Key={"PK": _pk(tenant_id), "SK": keys.face_pointer_sk(cid, fid)}
                    )
            if collection_id:
                batch.delete_item(
                    Key={"PK": _pk(tenant_id), "SK": keys.face_member_sk(collection_id, entity_id)}
                )
        if collection_id and live:
            # The index row may already be gone (index erasure deletes it last, but a
            # resumed job can reach here after it). The count is a display figure; the
            # rows above are the erasure.
            with contextlib.suppress(ClientError):
                _transact_write([_collection_face_count_item(tenant_id, collection_id, -live)])
        return len(rows)

    def clear_face_profile(self, tenant_id: str, entity_id: str) -> None:
        """Drop the home-index pointer, count and membership (index erasure). Idempotent."""
        profile = self.get_face_profile(tenant_id, entity_id) or {}
        collection_id = str(profile.get("collection_id") or "")
        _table().delete_item(Key={"PK": ek.entity_pk(tenant_id, entity_id), "SK": ek.FACE_PROFILE})
        if collection_id:
            _control().delete_item(
                Key={"PK": _pk(tenant_id), "SK": keys.face_member_sk(collection_id, entity_id)}
            )

    # ------------------------------------------------------------------
    # Evidence bindings
    # ------------------------------------------------------------------

    def attach_evidence(
        self,
        tenant_id: str,
        entity_id: str,
        *,
        modality: str,
        evidence_key: str,
        pointer: dict[str, str],
        source_asset_id: str,
        attached_by: dict[str, str],
        authorized_by: dict[str, str],
        ctx: ActivityContext,
    ) -> dict[str, Any]:
        """Write the binding, its reverse pointer and Activity in one transaction.

        The reverse row (``EVPTR#``) doubles as the uniqueness constraint: its
        conditional Put is what makes "one pointer, one identity per tenant" a
        transaction property rather than a read-then-write hope. Three outcomes:

        * fresh pointer → both rows written;
        * same entity retries → **converges** on the existing row, no error;
        * different entity holds it → ``EvidenceConflictError`` naming the
          holder — a review question, never a silent second binding.

        Same provenance rule as faces: a binding must record its authorization,
        a ``review_id`` for a human decision or a ``policy_ref`` plus run id for
        an unattended one.
        """
        if not (authorized_by.get("review_id") or authorized_by.get("policy_ref")):
            raise ValueError(
                "an evidence binding must record its authorization: review_id for "
                "a human decision, or policy_ref + run_id for an unattended one"
            )

        holder = self.get_evidence_holder(tenant_id, modality, evidence_key)
        if holder is not None:
            holder_id = str(holder.get("entity_id") or "")
            if holder_id != entity_id:
                raise EvidenceConflictError(modality, evidence_key, holder_id)
            existing = (
                _table()
                .get_item(
                    Key={
                        "PK": ek.entity_pk(tenant_id, entity_id),
                        "SK": ek.evidence_sk(modality, evidence_key),
                    }
                )
                .get("Item")
            )
            if existing is not None:
                return existing
            # Reverse row without a forward row: a prior deactivation raced or a
            # partial delete drifted. Fall through and rewrite both — the
            # transaction below tolerates the reverse row already naming us.

        now = _now()
        evidence_item = {
            "PK": ek.entity_pk(tenant_id, entity_id),
            "SK": ek.evidence_sk(modality, evidence_key),
            "item_type": "evidence_binding",
            "tenant_id": tenant_id,
            "entity_id": entity_id,
            "modality": modality,
            "evidence_key": evidence_key,
            "pointer": pointer,
            "status": "active",
            "attached_at": now,
            "source_asset_id": source_asset_id,
            "attached_by": attached_by,
            "authorized_by": authorized_by,
        }
        pointer_item = {
            "PK": _pk(tenant_id),
            "SK": keys.evidence_pointer_sk(modality, evidence_key),
            "item_type": "evidence_pointer",
            "tenant_id": tenant_id,
            "modality": modality,
            "evidence_key": evidence_key,
            "entity_id": entity_id,
        }
        try:
            _transact_write(
                [
                    {
                        "Put": {
                            "TableName": _table().name,
                            "Item": _marshal(evidence_item),
                            # A repeat attach converges above; reaching this Put
                            # with the row present means two writers raced.
                            "ConditionExpression": "attribute_not_exists(SK)",
                        }
                    },
                    {
                        "Put": {
                            "TableName": _control().name,
                            "Item": _marshal(pointer_item),
                            # Free, or already ours (the drift-repair path).
                            "ConditionExpression": ("attribute_not_exists(SK) OR entity_id = :eid"),
                            "ExpressionAttributeValues": _marshal({":eid": entity_id}),
                        }
                    },
                    lifecycle_check_item(tenant_id, entity_id),
                    activity_item(
                        ctx,
                        tenant_id,
                        entity_id,
                        "evidence.attached",
                        related=[{"kind": "asset", "id": source_asset_id, "role": "source"}]
                        if source_asset_id
                        else None,
                        details={"modality": modality, "evidenceKey": evidence_key},
                    )[0],
                    *_run_items(tenant_id, entity_id, ctx),
                    *idempotency_items(ctx),
                ],
                entity_id,
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "TransactionCanceledException":
                raise
            reasons = exc.response.get("CancellationReasons") or []
            if len(reasons) > 2 and reasons[2].get("Code") == "ConditionalCheckFailed":
                raise lifecycle_error(tenant_id, entity_id, reasons[2]) from exc
            # Lost a race. Re-read and classify: ours → converged; theirs →
            # conflict. Never a silent second binding either way.
            raced = self.get_evidence_holder(tenant_id, modality, evidence_key)
            raced_id = str((raced or {}).get("entity_id") or "")
            if raced_id == entity_id:
                existing = (
                    _table()
                    .get_item(
                        Key={
                            "PK": ek.entity_pk(tenant_id, entity_id),
                            "SK": ek.evidence_sk(modality, evidence_key),
                        }
                    )
                    .get("Item")
                )
                if existing is not None:
                    return existing
            raise EvidenceConflictError(modality, evidence_key, raced_id) from exc
        mark_idempotency_committed(ctx)
        return evidence_item

    def list_evidence(
        self,
        tenant_id: str,
        entity_id: str,
        *,
        modality: str | None = None,
        include_deactivated: bool = False,
    ) -> list[dict[str, Any]]:
        """Every evidence row for an identity, optionally one modality."""
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(ek.entity_pk(tenant_id, entity_id))
            & Key("SK").begins_with(ek.evidence_prefix(modality)),
            "ConsistentRead": True,
        }
        while True:
            response = _table().query(**kwargs)
            items.extend(response.get("Items", []))
            last = response.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        if include_deactivated:
            return items
        return [item for item in items if item.get("status") == "active"]

    def get_evidence_holder(
        self, tenant_id: str, modality: str, evidence_key: str
    ) -> dict[str, Any] | None:
        """Whose evidence is this pointer — a GetItem on the reverse row.

        Tenant-scoped by construction: the PK is the tenant partition, so the
        lookup cannot cross tenants even by a caller's mistake.
        """
        response = _control().get_item(
            Key={
                "PK": _pk(tenant_id),
                "SK": keys.evidence_pointer_sk(modality, evidence_key),
            }
        )
        return response.get("Item")

    def deactivate_evidence(
        self,
        tenant_id: str,
        entity_id: str,
        modality: str,
        evidence_key: str,
        *,
        ctx: ActivityContext,
    ) -> bool:
        """Retract a binding without losing the record of where it came from.

        The forward row stays with ``status: deactivated`` (same rationale as
        ``deactivate_face``); the reverse row is DELETED in the same transaction,
        which is what frees the pointer for a different identity — the conflict
        rule's escape hatch, and it is deliberate that it takes an explicit
        deactivation, never an overwrite.

        Returns ``False`` when there is no active binding for this key.
        """
        try:
            _transact_write(
                [
                    {
                        "Update": {
                            "TableName": _table().name,
                            "Key": _marshal(
                                {
                                    "PK": ek.entity_pk(tenant_id, entity_id),
                                    "SK": ek.evidence_sk(modality, evidence_key),
                                }
                            ),
                            "UpdateExpression": "SET #s = :d, deactivated_at = :now",
                            "ConditionExpression": "#s = :active",
                            "ExpressionAttributeNames": {"#s": "status"},
                            "ExpressionAttributeValues": _marshal(
                                {":d": "deactivated", ":active": "active", ":now": _now()}
                            ),
                        }
                    },
                    {
                        "Delete": {
                            "TableName": _control().name,
                            "Key": _marshal(
                                {
                                    "PK": _pk(tenant_id),
                                    "SK": keys.evidence_pointer_sk(modality, evidence_key),
                                }
                            ),
                            # Only if it is still ours — a pointer rebound after a
                            # prior deactivation belongs to someone else now.
                            "ConditionExpression": "entity_id = :eid",
                            "ExpressionAttributeValues": _marshal({":eid": entity_id}),
                        }
                    },
                    lifecycle_check_item(tenant_id, entity_id),
                    activity_item(
                        ctx,
                        tenant_id,
                        entity_id,
                        "evidence.removed",
                        details={"modality": modality, "evidenceKey": evidence_key},
                    )[0],
                    *_run_items(tenant_id, entity_id, ctx),
                    *idempotency_items(ctx),
                ],
                entity_id,
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "TransactionCanceledException":
                raise
            reasons = exc.response.get("CancellationReasons") or []
            codes = [r.get("Code") for r in reasons]
            if len(codes) > 2 and codes[2] == "ConditionalCheckFailed":
                raise lifecycle_error(tenant_id, entity_id, reasons[2]) from exc
            if codes[:2] and "ConditionalCheckFailed" in codes[:2]:
                return False  # not active, or the pointer is no longer ours
            raise
        mark_idempotency_committed(ctx)
        return True

    def list_tenant_evidence(self, tenant_id: str, modality: str) -> list[dict[str, Any]]:
        """Every ACTIVE forward evidence row of one modality in a tenant.

        Forward rows live in their entity's partition, so the tenant-wide answer comes
        from the reverse pointers (control table, ``EVPTR#{modality}#`` under the tenant,
        paged to the end): one pointer per active binding, naming its entity. Each
        pointer's forward row is then read from that entity's partition. A deactivated
        binding has no pointer; its vector was deleted when it was deactivated, so the
        voice purge and retention sweep, which need the pointer and ``attached_at`` of
        every binding that can still match, read every row they need.
        """
        pointers: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(_pk(tenant_id))
            & Key("SK").begins_with(f"{keys.EVPTR}{modality}#"),
        }
        while True:
            response = _control().query(**kwargs)
            pointers.extend(response.get("Items", []))
            last = response.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        rows: list[dict[str, Any]] = []
        for pointer in pointers:
            entity_id = str(pointer.get("entity_id") or "")
            evidence_key = str(pointer.get("SK") or "")[len(f"{keys.EVPTR}{modality}#") :]
            if not entity_id or not evidence_key:
                continue
            item = (
                _table()
                .get_item(
                    Key={
                        "PK": ek.entity_pk(tenant_id, entity_id),
                        "SK": ek.evidence_sk(modality, evidence_key),
                    },
                    ConsistentRead=True,
                )
                .get("Item")
            )
            if item is not None:
                rows.append(item)
        return rows

    def delete_evidence_row(self, tenant_id: str, row: dict[str, Any]) -> None:
        """Delete one forward evidence row and, if it still names the row's entity,
        its reverse pointer. Idempotent: an absent row or pointer is success."""
        entity_id = str(row.get("entity_id") or "")
        modality = str(row.get("modality") or "")
        evidence_key = str(row.get("evidence_key") or "")
        if not (entity_id and modality and evidence_key):
            return
        try:
            _client().delete_item(
                TableName=_control().name,
                Key=_marshal(
                    {"PK": _pk(tenant_id), "SK": keys.evidence_pointer_sk(modality, evidence_key)}
                ),
                ConditionExpression="entity_id = :eid",
                ExpressionAttributeValues=_marshal({":eid": entity_id}),
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
        _table().delete_item(
            Key={
                "PK": ek.entity_pk(tenant_id, entity_id),
                "SK": ek.evidence_sk(modality, evidence_key),
            }
        )

    def repoint_evidence(self, tenant_id: str, row: dict[str, Any], *, survivor_id: str) -> None:
        """Move one evidence binding from a merged-away identity to its survivor.

        One transaction: the survivor's forward row is written in its partition (absent
        before), the reverse pointer is re-pointed (only while it still names the
        loser), and the loser's forward row is deleted. The pointer moves with the row,
        so "whose evidence is this" answers the survivor the moment the merge commits.
        The vector itself holds no person id, so it does not change.

        A survivor that already holds the same pointer (both identities were bound to
        one vector, which the conflict rule prevents, but drift is possible) keeps its
        row; the loser's is simply deleted.
        """
        loser_id = str(row.get("entity_id") or "")
        modality = str(row.get("modality") or "")
        evidence_key = str(row.get("evidence_key") or "")
        if not (loser_id and modality and evidence_key) or loser_id == survivor_id:
            return
        survivor_key = {
            "PK": ek.entity_pk(tenant_id, survivor_id),
            "SK": ek.evidence_sk(modality, evidence_key),
        }
        loser_key = {
            "PK": ek.entity_pk(tenant_id, loser_id),
            "SK": ek.evidence_sk(modality, evidence_key),
        }
        moved = {
            **{k: v for k, v in row.items() if k not in ("PK", "SK")},
            **survivor_key,
            "entity_id": survivor_id,
            "repointed_from": loser_id,
            "repointed_at": _now(),
        }
        try:
            _client().transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": _table().name,
                            "Item": _marshal(moved),
                            "ConditionExpression": "attribute_not_exists(SK)",
                        }
                    },
                    {
                        "Update": {
                            "TableName": _control().name,
                            "Key": _marshal(
                                {
                                    "PK": _pk(tenant_id),
                                    "SK": keys.evidence_pointer_sk(modality, evidence_key),
                                }
                            ),
                            "UpdateExpression": "SET entity_id = :survivor",
                            "ConditionExpression": "entity_id = :loser",
                            "ExpressionAttributeValues": _marshal(
                                {":survivor": survivor_id, ":loser": loser_id}
                            ),
                        }
                    },
                    {"Delete": {"TableName": _table().name, "Key": _marshal(loser_key)}},
                ]
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "TransactionCanceledException":
                raise
            # Converged only when the survivor already holds this pointer (a retried
            # merge, or both bound by drift): then the loser's copy must not outlive
            # it. Anything else (the pointer names a third identity, or is missing)
            # is drift a person must look at, so it raises and the binding stays.
            survivor_row = _table().get_item(Key=survivor_key).get("Item")
            holder = self.get_evidence_holder(tenant_id, modality, evidence_key) or {}
            if survivor_row is None or str(holder.get("entity_id") or "") != survivor_id:
                raise
            _table().delete_item(Key=loser_key)

    def get_face_settings(self, tenant_id: str) -> dict[str, Any] | None:
        """The tenant's face switch row, or ``None`` (reads as ``off``)."""
        return (
            _control()
            .get_item(
                Key={"PK": _pk(tenant_id), "SK": keys.face_settings_sk()}, ConsistentRead=True
            )
            .get("Item")
        )

    def put_face_settings(
        self,
        tenant_id: str,
        *,
        faces: str,
        retention_days: int | None,
        cluster_retention_days: int | None,
        identity_review_team_id: str | None,
        updated_by: str,
    ) -> dict[str, Any]:
        """Store the tenant's face switch (the whole row; absent optionals are unset)."""
        item: dict[str, Any] = {
            "PK": _pk(tenant_id),
            "SK": keys.face_settings_sk(),
            "item_type": "face_settings",
            "tenant_id": tenant_id,
            "faces": faces,
            "updated_at": _now(),
            "updated_by": updated_by,
        }
        if retention_days is not None:
            item["face_retention_days"] = retention_days
        if cluster_retention_days is not None:
            item["face_cluster_unbound_retention_days"] = cluster_retention_days
        if identity_review_team_id:
            item["identity_review_team_id"] = identity_review_team_id
        _control().put_item(Item=item)
        return item

    def put_face_purge_record(
        self, tenant_id: str, *, requested_at: str, requested_by: str, counts: dict[str, int]
    ) -> dict[str, Any]:
        """The completion row of a tenant face purge (``FACEPURGE#{requested_at}``)."""
        item: dict[str, Any] = {
            "PK": _pk(tenant_id),
            "SK": keys.face_purge_sk(requested_at or _now()),
            "item_type": "face_purge",
            "tenant_id": tenant_id,
            "requested_at": requested_at,
            "requested_by": requested_by,
            "completed_at": _now(),
            "step_counts": dict(counts),
        }
        try:
            # The first completion for a request time stands: a replayed purge must not
            # overwrite the counts of the deletions that already happened.
            _control().put_item(Item=item, ConditionExpression="attribute_not_exists(SK)")
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            stored = (
                _control()
                .get_item(Key={"PK": item["PK"], "SK": item["SK"]}, ConsistentRead=True)
                .get("Item")
            )
            return stored or item
        return item

    def get_voice_settings(self, tenant_id: str) -> dict[str, Any] | None:
        """The tenant's voiceprint settings row, or ``None`` (reads as ``off``).

        A tenant-lifetime row, so it lives on the control table under the tenant.
        """
        return (
            _control()
            .get_item(Key={"PK": _pk(tenant_id), "SK": keys.voice_settings_sk()})
            .get("Item")
        )

    def put_voice_settings(
        self,
        tenant_id: str,
        *,
        voiceprints: str,
        retention_days: int | None,
        updated_by: str,
        cluster_retention_days: int | None = None,
    ) -> dict[str, Any]:
        item: dict[str, Any] = {
            "PK": _pk(tenant_id),
            "SK": keys.voice_settings_sk(),
            "item_type": "voice_settings",
            "tenant_id": tenant_id,
            "voiceprints": voiceprints,
            "updated_at": _now(),
            "updated_by": updated_by,
        }
        if retention_days is not None:
            item["voiceprint_retention_days"] = retention_days
        if cluster_retention_days is not None:
            item["voice_cluster_unbound_retention_days"] = cluster_retention_days
        _control().put_item(Item=item)
        return item

    def delete_evidence_rows(self, tenant_id: str, entity_id: str) -> int:
        """Delete every evidence row for an identity (erasure only).

        Forward rows are enumerated by prefix; each row's reverse key is derived
        and deleted **conditionally on still naming this entity** — a pointer
        deactivated here and since rebound to another identity is that identity's
        record, and erasing person A must never unbind person B's evidence.
        Returns the forward-row count, matching ``delete_face_rows``.
        """
        rows = self.list_evidence(tenant_id, entity_id, include_deactivated=True)
        for row in rows:
            modality = str(row.get("modality") or "")
            evidence_key = str(row.get("evidence_key") or "")
            if not modality or not evidence_key:
                continue
            try:
                _client().delete_item(
                    TableName=_control().name,
                    Key=_marshal(
                        {
                            "PK": _pk(tenant_id),
                            "SK": keys.evidence_pointer_sk(modality, evidence_key),
                        }
                    ),
                    ConditionExpression="entity_id = :eid",
                    ExpressionAttributeValues=_marshal({":eid": entity_id}),
                )
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") != ("ConditionalCheckFailedException"):
                    raise
        with _table().batch_writer() as batch:
            for row in rows:
                batch.delete_item(Key={"PK": row["PK"], "SK": row["SK"]})
        return len(rows)

    # ------------------------------------------------------------------
    # Contribution ledger + aggregates
    # ------------------------------------------------------------------

    def list_contributions(
        self,
        tenant_id: str,
        entity_id: str,
        dimension_type: str | None = None,
        dimension_id: str | None = None,
    ) -> list[dict[str, Any]]:
        prefix = ek.ledger_prefix(dimension_type, dimension_id)
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(ek.entity_pk(tenant_id, entity_id))
            & Key("SK").begins_with(prefix),
            "ConsistentRead": True,
        }
        while True:
            response = _table().query(**kwargs)
            items.extend(response.get("Items", []))
            last = response.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return items

    def replace_contribution(
        self,
        tenant_id: str,
        entity_id: str,
        *,
        dimension_type: str,
        dimension_id: str,
        run_id: str,
        asset_id: str,
        segment_namespace_version: int,
        appearance_count: int,
        screen_time_ms: int,
        first_seen_at: str,
        last_seen_at: str,
        superseded_run_ids: list[str] | None = None,
    ) -> None:
        """Write this run's contribution, deleting any it supersedes, in one transaction.

        Both halves together is the point: a rerun of the same asset must not be
        able to leave the previous run's contribution behind, and doing it in two
        calls means a crash between them doubles the aggregate permanently.
        """
        items: list[dict[str, Any]] = []
        for stale in superseded_run_ids or []:
            if stale == run_id:
                continue
            items.append(
                {
                    "Delete": {
                        "TableName": _table().name,
                        "Key": _marshal(
                            {
                                "PK": ek.entity_pk(tenant_id, entity_id),
                                "SK": ek.ledger_sk(dimension_type, dimension_id, stale),
                            }
                        ),
                    }
                }
            )
        items.append(
            {
                "Put": {
                    "TableName": _table().name,
                    "Item": _marshal(
                        {
                            "PK": ek.entity_pk(tenant_id, entity_id),
                            "SK": ek.ledger_sk(dimension_type, dimension_id, run_id),
                            "item_type": "rollup_contribution",
                            "tenant_id": tenant_id,
                            "entity_id": entity_id,
                            "dimension_type": dimension_type,
                            "dimension_id": dimension_id,
                            "run_id": run_id,
                            "asset_id": asset_id,
                            "segment_namespace_version": segment_namespace_version,
                            "appearance_count": appearance_count,
                            "screen_time_ms": screen_time_ms,
                            "first_seen_at": first_seen_at,
                            "last_seen_at": last_seen_at,
                            "computed_at": _now(),
                        }
                    ),
                }
            }
        )
        _client().transact_write_items(TransactItems=items)

    def write_aggregate(
        self,
        tenant_id: str,
        entity_id: str,
        *,
        dimension_type: str,
        dimension_id: str,
        contributions: list[dict[str, Any]],
        expected_hash: str | None,
    ) -> dict[str, Any]:
        """Fold the ledger into the aggregate under a conditional write.

        The fold is over what the ledger says, never over the event that triggered
        it — which is what makes duplicate and out-of-order delivery harmless:
        both re-derive the same total. ``expected_hash`` is the caller's view of
        the ledger; if another worker folded a different set first, this write
        loses and the caller re-reads.
        """
        aggregate = fold_contributions(contributions)
        aggregate.update(
            {
                "PK": ek.entity_pk(tenant_id, entity_id),
                "SK": ek.rollup_sk(dimension_type, dimension_id),
                "item_type": "entity_rollup",
                "tenant_id": tenant_id,
                "entity_id": entity_id,
                "dimension_type": dimension_type,
                "dimension_id": dimension_id,
                "updated_at": _now(),
            }
        )
        try:
            if expected_hash is None:
                _table().put_item(
                    Item=aggregate,
                    ConditionExpression="attribute_not_exists(SK) OR attribute_not_exists(contributions_hash)",
                )
            else:
                _table().put_item(
                    Item=aggregate,
                    ConditionExpression="attribute_not_exists(SK) OR contributions_hash = :h",
                    ExpressionAttributeValues={":h": expected_hash},
                )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise StaleAggregateError(
                    f"aggregate {entity_id}/{dimension_type}/{dimension_id} was folded "
                    "concurrently; re-read the ledger and retry"
                ) from exc
            raise
        return aggregate

    def get_aggregate(
        self, tenant_id: str, entity_id: str, dimension_type: str, dimension_id: str
    ) -> dict[str, Any] | None:
        response = _table().get_item(
            Key={
                "PK": ek.entity_pk(tenant_id, entity_id),
                "SK": ek.rollup_sk(dimension_type, dimension_id),
            }
        )
        return response.get("Item")

    def list_aggregates(
        self, tenant_id: str, entity_id: str, dimension_type: str | None = None
    ) -> list[dict[str, Any]]:
        prefix = ek.rollup_prefix(dimension_type)
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(ek.entity_pk(tenant_id, entity_id))
            & Key("SK").begins_with(prefix),
            "ConsistentRead": True,
        }
        while True:
            response = _table().query(**kwargs)
            items.extend(response.get("Items", []))
            last = response.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return items

    def put_asset_rollup(
        self,
        tenant_id: str,
        *,
        asset_id: str,
        entity_id: str,
        appearance_count: int,
        screen_time_ms: int,
        first_seen_at: str,
        last_seen_at: str,
    ) -> None:
        """The reverse view: "who is in this asset, ranked by screen time"."""
        _table().put_item(
            Item={
                "PK": ek.asset_pk(tenant_id, asset_id),
                "SK": ek.asset_rollup_sk(entity_id),
                "item_type": "asset_rollup",
                "tenant_id": tenant_id,
                "asset_id": asset_id,
                "entity_id": entity_id,
                "appearance_count": appearance_count,
                "screen_time_ms": screen_time_ms,
                "first_seen_at": first_seen_at,
                "last_seen_at": last_seen_at,
                "updated_at": _now(),
            }
        )

    def list_asset_rollups(self, tenant_id: str, asset_id: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(ek.asset_pk(tenant_id, asset_id))
            & Key("SK").begins_with(ek.AROLLUP)
        }
        while True:
            response = _table().query(**kwargs)
            items.extend(response.get("Items", []))
            last = response.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        # Screen time descending — the ranking the reverse view exists to serve.
        return sorted(items, key=lambda i: _num(i.get("screen_time_ms")), reverse=True)

    def delete_rollups(self, tenant_id: str, entity_id: str) -> int:
        """Delete every aggregate, ledger row and reverse view for an identity."""
        aggregates = self.list_aggregates(tenant_id, entity_id)
        contributions = self.list_contributions(tenant_id, entity_id)
        asset_ids = {str(row.get("asset_id")) for row in contributions if row.get("asset_id")}
        with _table().batch_writer() as batch:
            for row in (*aggregates, *contributions):
                batch.delete_item(Key={"PK": row["PK"], "SK": row["SK"]})
            for asset_id in asset_ids:
                batch.delete_item(
                    Key={
                        "PK": ek.asset_pk(tenant_id, asset_id),
                        "SK": ek.asset_rollup_sk(entity_id),
                    }
                )
        return len(aggregates) + len(contributions) + len(asset_ids)

    def reparent_contributions(
        self, tenant_id: str, *, loser_entity_id: str, winner_entity_id: str
    ) -> int:
        """Move a merged identity's ledger rows under the surviving id.

        Only possible because the ledger exists: with aggregates alone there would
        be nothing to re-fold from, and the merged identity's screen time would
        either vanish or be double-counted depending on which total was kept.
        """
        rows = self.list_contributions(tenant_id, loser_entity_id)
        moved = 0
        with _table().batch_writer() as batch:
            for row in rows:
                dimension_type = str(row.get("dimension_type") or "")
                dimension_id = str(row.get("dimension_id") or "")
                run_id = str(row.get("run_id") or "")
                if not (dimension_type and dimension_id and run_id):
                    continue
                moved_row = dict(row)
                moved_row["PK"] = ek.entity_pk(tenant_id, winner_entity_id)
                moved_row["SK"] = ek.ledger_sk(dimension_type, dimension_id, run_id)
                moved_row["entity_id"] = winner_entity_id
                moved_row["merged_from_entity_id"] = loser_entity_id
                batch.put_item(Item=moved_row)
                batch.delete_item(Key={"PK": row["PK"], "SK": row["SK"]})
                moved += 1
        return moved

    # ------------------------------------------------------------------
    # Tenant collection registry + face indexes
    # ------------------------------------------------------------------

    def get_collection(self, tenant_id: str, collection_id: str) -> dict[str, Any] | None:
        response = _control().get_item(
            Key={"PK": _pk(tenant_id), "SK": keys.face_collection_sk(collection_id)}
        )
        item = response.get("Item")
        return _normalize_collection_row(item) if item is not None else None

    def claim_collection(
        self,
        tenant_id: str,
        collection_id: str,
        *,
        index_slug: str = "default",
        display_name: str = "",
        searchable: bool = True,
        created_by: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        """Claim the right to provision the DEFAULT collection. ``None`` = somebody else won.

        Idempotent by construction: the winner writes ``provisioning`` under a
        conditional put and then calls ``CreateCollection``; losers read the
        winner's row and poll. Without the claim, two concurrent first-attachments
        both call ``CreateCollection`` and one gets a
        ``ResourceAlreadyExistsException`` it has to know to treat as success.

        Custom indexes go through :meth:`claim_custom_collection`, which is the same
        claim plus the cap counter in one transaction.
        """
        item = _new_collection_item(
            tenant_id,
            collection_id,
            index_slug=index_slug,
            display_name=display_name,
            is_default=True,
            searchable=searchable,
            created_by=created_by,
        )
        try:
            _control().put_item(Item=item, ConditionExpression="attribute_not_exists(SK)")
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return None
            raise
        return item

    def claim_custom_collection(
        self,
        tenant_id: str,
        collection_id: str,
        *,
        default_collection_id: str,
        index_slug: str,
        display_name: str,
        searchable: bool,
        created_by: dict[str, str],
        max_custom: int,
    ) -> dict[str, Any]:
        """Claim a CUSTOM index — the row and the cap counter in ONE transaction.

        Two conditions, both transaction properties rather than read-then-write hopes:

        * ``attribute_not_exists(SK)`` on the new row — slug uniqueness;
        * ``custom_index_count < :cap`` on the default row — the per-tenant cap.

        Raises:
            FaceIndexConflictError: the slug already exists.
            FaceIndexCapError: the tenant already holds ``max_custom`` custom indexes.
        """
        item = _new_collection_item(
            tenant_id,
            collection_id,
            index_slug=index_slug,
            display_name=display_name,
            is_default=False,
            searchable=searchable,
            created_by=created_by,
        )
        try:
            _client().transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": _control().name,
                            "Item": _marshal(item),
                            "ConditionExpression": "attribute_not_exists(SK)",
                        }
                    },
                    {
                        "Update": {
                            "TableName": _control().name,
                            "Key": _marshal(
                                {
                                    "PK": _pk(tenant_id),
                                    "SK": keys.face_collection_sk(default_collection_id),
                                }
                            ),
                            "UpdateExpression": (
                                "SET custom_index_count = if_not_exists(custom_index_count, :zero) + :one, "
                                "updated_at = :now"
                            ),
                            # The default row must exist and be active — a custom index on a
                            # tenant whose default has not been provisioned yet is a tenant
                            # nobody can enroll into.
                            "ConditionExpression": (
                                "attribute_exists(SK) AND #s = :active AND "
                                "(attribute_not_exists(custom_index_count) OR custom_index_count < :cap)"
                            ),
                            "ExpressionAttributeNames": {"#s": "status"},
                            "ExpressionAttributeValues": _marshal(
                                {
                                    ":zero": 0,
                                    ":one": 1,
                                    ":cap": max_custom,
                                    ":active": "active",
                                    ":now": _now(),
                                }
                            ),
                        }
                    },
                ]
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "TransactionCanceledException":
                raise
            reasons = exc.response.get("CancellationReasons") or []
            codes = [str(reason.get("Code") or "") for reason in reasons]
            if len(codes) >= 1 and codes[0] == "ConditionalCheckFailed":
                raise FaceIndexConflictError(index_slug) from exc
            if len(codes) >= 2 and codes[1] == "ConditionalCheckFailed":
                raise FaceIndexCapError(max_custom) from exc
            raise
        return item

    def take_over_stale_claim(
        self, tenant_id: str, collection_id: str, *, lease_seconds: int
    ) -> dict[str, Any] | None:
        """Re-claim a ``provisioning`` row whose lease has lapsed. ``None`` = not stale.

        Without this a claimant that died between the claim and ``activate_collection``
        leaves every later caller polling a row that will never flip — the tenant is
        wedged until somebody edits DynamoDB by hand.
        """
        cutoff = datetime.fromtimestamp(
            datetime.now(UTC).timestamp() - lease_seconds, tz=UTC
        ).isoformat()
        now = _now()
        try:
            response = _control().update_item(
                Key={"PK": _pk(tenant_id), "SK": keys.face_collection_sk(collection_id)},
                UpdateExpression="SET claimed_at = :now, updated_at = :now",
                ConditionExpression="#s = :prov AND (attribute_not_exists(claimed_at) OR claimed_at < :cutoff)",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":now": now,
                    ":prov": "provisioning",
                    ":cutoff": cutoff,
                },
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return None
            raise
        return _normalize_collection_row(response.get("Attributes") or {})

    def rollback_claim(
        self, tenant_id: str, collection_id: str, *, default_collection_id: str | None
    ) -> None:
        """Undo a claim whose provisioning was refused (e.g. model-version mismatch).

        Deletes the claimed row and, for a custom index, gives the cap slot back.
        Best-effort: a failure here leaves a stale ``provisioning`` row the lease
        takeover will eventually reclaim.
        """
        items: list[dict[str, Any]] = [
            {
                "Delete": {
                    "TableName": _control().name,
                    "Key": _marshal(
                        {"PK": _pk(tenant_id), "SK": keys.face_collection_sk(collection_id)}
                    ),
                    "ConditionExpression": "#s = :prov",
                    "ExpressionAttributeNames": {"#s": "status"},
                    "ExpressionAttributeValues": _marshal({":prov": "provisioning"}),
                }
            }
        ]
        if default_collection_id:
            items.append(_decrement_custom_count_item(tenant_id, default_collection_id))
        _client().transact_write_items(TransactItems=items)

    def activate_collection(
        self, tenant_id: str, collection_id: str, *, face_model_version: str, arn: str
    ) -> None:
        _control().update_item(
            Key={"PK": _pk(tenant_id), "SK": keys.face_collection_sk(collection_id)},
            UpdateExpression=(
                "SET #s = :active, face_model_version = :fmv, arn = :arn, updated_at = :now"
            ),
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":active": "active",
                ":fmv": face_model_version,
                ":arn": arn,
                ":now": _now(),
            },
        )

    def list_collections(self, tenant_id: str) -> list[dict[str, Any]]:
        response = _control().query(
            KeyConditionExpression=Key("PK").eq(_pk(tenant_id))
            & Key("SK").begins_with(keys.FACECOLLECTION)
        )
        return [_normalize_collection_row(item) for item in response.get("Items", [])]

    def get_collection_by_slug(self, tenant_id: str, index_slug: str) -> dict[str, Any] | None:
        """Resolve a slug WITHOUT re-deriving the id — the registry is authoritative."""
        for row in self.list_collections(tenant_id):
            if row.get("index_slug") == index_slug:
                return row
        return None

    def update_collection_metadata(
        self,
        tenant_id: str,
        collection_id: str,
        *,
        display_name: str | None = None,
        searchable: bool | None = None,
    ) -> dict[str, Any]:
        """Metadata PATCH, conditional on the row being active."""
        sets = ["updated_at = :now"]
        values: dict[str, Any] = {":now": _now(), ":active": "active"}
        if display_name is not None:
            sets.append("display_name = :dn")
            values[":dn"] = display_name
        if searchable is not None:
            sets.append("searchable = :srch")
            values[":srch"] = searchable
        response = _control().update_item(
            Key={"PK": _pk(tenant_id), "SK": keys.face_collection_sk(collection_id)},
            UpdateExpression="SET " + ", ".join(sets),
            ConditionExpression="#s = :active",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues=values,
            ReturnValues="ALL_NEW",
        )
        return _normalize_collection_row(response.get("Attributes") or {})

    def mark_collection_erasing(self, tenant_id: str, collection_id: str) -> None:
        _control().update_item(
            Key={"PK": _pk(tenant_id), "SK": keys.face_collection_sk(collection_id)},
            UpdateExpression="SET #s = :erasing, updated_at = :now",
            ConditionExpression="attribute_exists(SK) AND is_default <> :true",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":erasing": "erasing", ":now": _now(), ":true": True},
        )

    def delete_collection_row(
        self, tenant_id: str, collection_id: str, *, default_collection_id: str
    ) -> None:
        """Remove an erased custom index's row and give its cap slot back — one transaction."""
        _client().transact_write_items(
            TransactItems=[
                {
                    "Delete": {
                        "TableName": _control().name,
                        "Key": _marshal(
                            {"PK": _pk(tenant_id), "SK": keys.face_collection_sk(collection_id)}
                        ),
                    }
                },
                _decrement_custom_count_item(tenant_id, default_collection_id),
            ]
        )

    def delete_default_collection_row(self, tenant_id: str, collection_id: str) -> None:
        """Remove the DEFAULT index's row — tenant deletion only; no cap slot to return."""
        _control().delete_item(
            Key={"PK": _pk(tenant_id), "SK": keys.face_collection_sk(collection_id)}
        )

    def page_profiles_by_collection(
        self,
        tenant_id: str,
        collection_id: str,
        *,
        start_key: dict[str, Any] | None = None,
        limit: int = 50,
    ) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        """One page of identities homed in *collection_id* (``FACEMEMBER#`` rows).

        Each row carries ``entity_id`` and ``collection_id``. Callers loop on
        ``last_key``, never on ``len(items)``. Erasure and the management count both
        use this; both are bounded per invocation by the page size.
        """
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(_pk(tenant_id))
            & Key("SK").begins_with(keys.face_member_prefix(collection_id)),
            "Limit": limit,
        }
        if start_key:
            kwargs["ExclusiveStartKey"] = start_key
        response = _control().query(**kwargs)
        return response.get("Items", []), response.get("LastEvaluatedKey")

    # ------------------------------------------------------------------
    # Entity-type → index routing rows
    # ------------------------------------------------------------------

    def find_collection_for_type(self, tenant_id: str, entity_type_id: str) -> str | None:
        """The collection id an entity type enrolls into, or ``None`` for the default."""
        if not entity_type_id:
            return None
        response = _control().get_item(
            Key={"PK": _pk(tenant_id), "SK": keys.face_index_route_sk(entity_type_id)}
        )
        item = response.get("Item")
        return str(item["collection_id"]) if item else None

    def list_type_routes(self, tenant_id: str) -> dict[str, str]:
        """``{entity_type_id: collection_id}`` for every routed type in the tenant."""
        response = _control().query(
            KeyConditionExpression=Key("PK").eq(_pk(tenant_id))
            & Key("SK").begins_with(keys.FACEINDEXROUTE)
        )
        return {
            str(item["entity_type_id"]): str(item["collection_id"])
            for item in response.get("Items", [])
        }

    def set_type_routes(
        self, tenant_id: str, collection_id: str, entity_type_ids: list[str]
    ) -> None:
        """Make exactly *entity_type_ids* route to *collection_id* — one transaction.

        Routes for this collection not in the list are deleted; listed types routed
        elsewhere are moved. A type appearing on two indexes is therefore impossible
        rather than merely avoided.
        """
        current = self.list_type_routes(tenant_id)
        wanted = set(entity_type_ids)
        now = _now()
        items: list[dict[str, Any]] = []
        for type_id, existing_cid in current.items():
            if existing_cid == collection_id and type_id not in wanted:
                items.append(
                    {
                        "Delete": {
                            "TableName": _control().name,
                            "Key": _marshal(
                                {"PK": _pk(tenant_id), "SK": keys.face_index_route_sk(type_id)}
                            ),
                        }
                    }
                )
        for type_id in sorted(wanted):
            if current.get(type_id) == collection_id:
                continue
            items.append(
                {
                    "Put": {
                        "TableName": _control().name,
                        "Item": _marshal(
                            {
                                "PK": _pk(tenant_id),
                                "SK": keys.face_index_route_sk(type_id),
                                "item_type": "face_index_route",
                                "tenant_id": tenant_id,
                                "entity_type_id": type_id,
                                "collection_id": collection_id,
                                "updated_at": now,
                            }
                        ),
                    }
                }
            )
        if not items:
            return
        # TransactWriteItems caps at 100 items; a tenant has far fewer types than that.
        _client().transact_write_items(TransactItems=items)

    def clear_type_routes_for(self, tenant_id: str, collection_id: str) -> int:
        """Remove every routing row pointing at *collection_id*. Returns the count."""
        current = self.list_type_routes(tenant_id)
        doomed = [t for t, cid in current.items() if cid == collection_id]
        if not doomed:
            return 0
        with _control().batch_writer() as batch:
            for type_id in doomed:
                batch.delete_item(
                    Key={"PK": _pk(tenant_id), "SK": keys.face_index_route_sk(type_id)}
                )
        return len(doomed)

    # ------------------------------------------------------------------
    # Tenant lifecycle projection
    # ------------------------------------------------------------------

    def put_tenant_lifecycle(
        self, tenant_id: str, status: str, *, observed_at: str | None = None
    ) -> None:
        """Record what the tenants domain last told us about *tenant_id*.

        Last-writer-wins on ``observed_at`` so a late-delivered ``TenantCreated``
        cannot resurrect a tenant a later ``TenantDeleted`` already retired.
        """
        when = observed_at or _now()
        try:
            _control().update_item(
                Key={"PK": keys.SYSTEM_TENANTS_PK, "SK": keys.tenant_lifecycle_sk(tenant_id)},
                UpdateExpression=(
                    "SET item_type = :t, tenant_id = :tid, #s = :status, observed_at = :when"
                ),
                ConditionExpression="attribute_not_exists(observed_at) OR observed_at <= :when",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":t": "tenant_lifecycle",
                    ":tid": tenant_id,
                    ":status": status,
                    ":when": when,
                },
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise

    def get_tenant_lifecycle(self, tenant_id: str) -> dict[str, Any] | None:
        response = _control().get_item(
            Key={"PK": keys.SYSTEM_TENANTS_PK, "SK": keys.tenant_lifecycle_sk(tenant_id)}
        )
        return response.get("Item")

    def list_active_tenants(self) -> list[str]:
        """Tenant ids the projection currently marks ``active``."""
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(keys.SYSTEM_TENANTS_PK)
            & Key("SK").begins_with(keys.TENANTLIFECYCLE),
        }
        while True:
            response = _control().query(**kwargs)
            items.extend(response.get("Items", []))
            last = response.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return sorted(str(i["tenant_id"]) for i in items if str(i.get("status") or "") == "active")

    # ------------------------------------------------------------------
    # Match exclusions
    # ------------------------------------------------------------------

    def put_match_exclusion(
        self,
        tenant_id: str,
        *,
        entity_a: str,
        entity_b: str,
        scope: str,
        expires_at: str,
        decided_by: dict[str, str],
        review_id: str | None = None,
        ctx: ActivityContext,
    ) -> None:
        """Record a keep-distinct decision, both directions.

        Both directions because the constraint is symmetric and a single-table key
        is not — and because the read side is "constraints involving THIS entity",
        which a canonical ordering would force every caller to reconstruct
        correctly. Two small rows is cheaper than one subtle rule.

        Scoped and expiring by design: a permanent tenant-wide "never match these
        two" suppresses future CORRECT matches after an appearance change.
        """
        now = _now()
        base = {
            "item_type": "match_exclusion",
            "tenant_id": tenant_id,
            "scope": scope,
            "expires_at": expires_at,
            "decided_by": decided_by,
            "created_at": now,
        }
        if review_id:
            base["review_id"] = review_id
        # One transaction: both rows, a lifecycle check on both entities, and
        # Activity on both (primary on the first, mirror on the second).
        write = EntityWrite(tenant_id, ctx)
        for role, (first, second) in enumerate(((entity_a, entity_b), (entity_b, entity_a))):
            write.put(
                {
                    **base,
                    "PK": ek.entity_pk(tenant_id, first),
                    "SK": ek.match_exclusion_sk(second),
                    "entity_id": first,
                    "other_entity_id": second,
                }
            )
            write.check(first, LIVE)
            write.activity(
                first,
                "match_exclusion.added",
                role=ROLE_MIRROR if role else "primary",
                related=[{"kind": "entity", "id": second}],
                details={
                    "scope": scope,
                    "expiresAt": expires_at,
                    **({"reviewId": review_id} if review_id else {}),
                },
            )
        write.commit()

    def remove_match_exclusion(
        self, tenant_id: str, entity_a: str, entity_b: str, *, ctx: ActivityContext
    ) -> bool:
        """Delete both rows of one exclusion with Activity on both; ``False`` if absent.

        Both rows must exist: a half-present pair is drift, and refusing it (rather
        than deleting the half that is there) keeps "removed" meaning removed.
        Lifecycle is ``REMOVABLE``, so an exclusion naming a trashed identity can
        still be lifted.
        """
        write = EntityWrite(tenant_id, ctx)
        for role, (first, second) in enumerate(((entity_a, entity_b), (entity_b, entity_a))):
            write.delete(
                {"PK": ek.entity_pk(tenant_id, first), "SK": ek.match_exclusion_sk(second)},
                condition="attribute_exists(SK)",
                label="match_exclusion",
            )
            write.check(first, REMOVABLE)
            write.activity(
                first,
                "match_exclusion.removed",
                role=ROLE_MIRROR if role else "primary",
                related=[{"kind": "entity", "id": second}],
            )
        try:
            write.commit()
        except ConditionFailed:
            return False
        return True

    def list_match_exclusions(
        self, tenant_id: str, entity_ids: list[str], *, now: str | None = None
    ) -> list[dict[str, Any]]:
        """Live constraints involving any of *entity_ids*.

        Expired rows are filtered at read time rather than reaped, because a
        suppression that has lapsed must stop applying immediately — waiting for a
        sweeper would keep suppressing a correct match for however long the
        schedule takes.
        """
        cutoff = now or _now()
        found: list[dict[str, Any]] = []
        for entity_id in entity_ids:
            response = _table().query(
                KeyConditionExpression=Key("PK").eq(ek.entity_pk(tenant_id, entity_id))
                & Key("SK").begins_with(ek.MATCH_EXCLUSION),
                ConsistentRead=True,
            )
            for row in response.get("Items", []):
                expires = str(row.get("expires_at") or "")
                if expires and expires <= cutoff:
                    continue
                found.append(row)
        return found

    def delete_match_exclusions(self, tenant_id: str, entity_id: str) -> int:
        """Delete both sides of every constraint naming *entity_id*.

        A "keep these two distinct" decision is a record ABOUT an erased person and
        cannot outlive them — which is why the reverse rows have to go too, and why
        writing both directions above is what makes that possible without a scan.
        """
        response = _table().query(
            KeyConditionExpression=Key("PK").eq(ek.entity_pk(tenant_id, entity_id))
            & Key("SK").begins_with(ek.MATCH_EXCLUSION),
            ConsistentRead=True,
        )
        rows = response.get("Items", [])
        with _table().batch_writer() as batch:
            for row in rows:
                batch.delete_item(Key={"PK": row["PK"], "SK": row["SK"]})
                other = str(row.get("other_entity_id") or "")
                if other:
                    batch.delete_item(
                        Key={
                            "PK": ek.entity_pk(tenant_id, other),
                            "SK": ek.match_exclusion_sk(entity_id),
                        }
                    )
        return len(rows)

    # ------------------------------------------------------------------
    # Erasure completion record
    # ------------------------------------------------------------------

    def get_face_index_erasure_record(
        self, tenant_id: str, collection_id: str
    ) -> dict[str, Any] | None:
        response = _control().get_item(
            Key={"PK": _pk(tenant_id), "SK": keys.face_index_erased_sk(collection_id)}
        )
        return response.get("Item")

    def put_face_index_erasure_record(
        self,
        tenant_id: str,
        collection_id: str,
        *,
        requested_by: dict[str, str],
        status: str,
        step_counts: dict[str, int] | None = None,
        start_key: dict[str, Any] | None = None,
        clear_start_key: bool = False,
    ) -> dict[str, Any]:
        """Checkpoint an INDEX erasure.

        Same shape as the per-entity record below, plus ``start_key`` — the paginated
        profile walk's continuation token — so a resumed job continues from the page it
        stopped on rather than re-walking (and re-deleting nothing) from the start.
        """
        existing = self.get_face_index_erasure_record(tenant_id, collection_id) or {}
        item: dict[str, Any] = {
            "PK": _pk(tenant_id),
            "SK": keys.face_index_erased_sk(collection_id),
            "item_type": "face_index_erasure_record",
            "tenant_id": tenant_id,
            "collection_id": collection_id,
            "requested_by": existing.get("requested_by") or requested_by,
            "status": status,
            "step_counts": {
                k: _num(v)
                for k, v in {**(existing.get("step_counts") or {}), **(step_counts or {})}.items()
            },
            "started_at": existing.get("started_at") or _now(),
            "updated_at": _now(),
        }
        if not clear_start_key:
            token = start_key if start_key is not None else existing.get("start_key")
            if token:
                item["start_key"] = token
        if status == "completed":
            item["completed_at"] = _now()
        _control().put_item(Item=item)
        return item

    def get_erasure_record(self, tenant_id: str, entity_id: str) -> dict[str, Any] | None:
        response = _control().get_item(Key={"PK": _pk(tenant_id), "SK": keys.erased_sk(entity_id)})
        return response.get("Item")

    def put_erasure_record(
        self,
        tenant_id: str,
        entity_id: str,
        *,
        requested_by: dict[str, str],
        step_counts: dict[str, int],
        completed_steps: list[str],
        status: str,
    ) -> dict[str, Any]:
        """Checkpoint the purge job. Written after every step, not only at the end.

        That is what makes partial failure resumable: the worker reads this record
        to find where it stopped, and every step is idempotent so replaying the
        failed one is safe. While the job is not complete it keeps its ``GSI_JOB``
        keys with the next attempt :data:`PURGE_LEASE_SECONDS` ahead, so a worker
        that dies is resumed once its lease runs out. The record is the PII-free
        tombstone too: ids, reason, counts and times only.
        """
        existing = self.get_erasure_record(tenant_id, entity_id) or {}
        now = datetime.now(UTC)
        item = {
            "PK": _pk(tenant_id),
            "SK": keys.erased_sk(entity_id),
            "item_type": "erasure_record",
            "tenant_id": tenant_id,
            "entity_id": entity_id,
            "requested_by": requested_by,
            "reason": existing.get("reason") or PURGE_REASON_ERASURE,
            "status": status,
            "step_counts": {**(existing.get("step_counts") or {}), **step_counts},
            "completed_steps": sorted({*(existing.get("completed_steps") or []), *completed_steps}),
            "started_at": existing.get("started_at") or now.isoformat(),
            "updated_at": now.isoformat(),
        }
        if status == "completed":
            item["completed_at"] = now.isoformat()
        else:
            item.update(
                ek.job_keys(tenant_id, entity_id, int(now.timestamp()) + PURGE_LEASE_SECONDS)
            )
        _control().put_item(Item=item)
        return item

    def purge_job_item(
        self, tenant_id: str, entity_id: str, *, reason: str, requested_by: dict[str, str]
    ) -> dict[str, Any]:
        """The first job/tombstone row, written in the purge claim's transaction.

        Due immediately, so the resumer starts it if the caller's own start fails.
        """
        if reason not in PURGE_REASONS:
            raise ValueError(f"unknown purge reason {reason!r}")
        now = datetime.now(UTC)
        return {
            "PK": _pk(tenant_id),
            "SK": keys.erased_sk(entity_id),
            "item_type": "erasure_record",
            "tenant_id": tenant_id,
            "entity_id": entity_id,
            "requested_by": requested_by,
            "reason": reason,
            "status": "in_progress",
            "step_counts": {},
            "completed_steps": [],
            "started_at": now.isoformat(),
            "updated_at": now.isoformat(),
            **ek.job_keys(tenant_id, entity_id, int(now.timestamp())),
        }

    def due_purge_jobs(
        self, *, now: float | None = None, limit: int = 100
    ) -> list[tuple[str, str]]:
        """``(tenant_id, entity_id)`` of jobs whose next attempt is due, oldest first."""
        cutoff = int(now if now is not None else datetime.now(UTC).timestamp())
        due: list[tuple[str, str, str]] = []
        for shard in range(ek.SHARDS):
            response = _control().query(
                IndexName=ek.JOB_INDEX,
                KeyConditionExpression=Key("JOB_PK").eq(f"JOB#{shard:02d}")
                & Key("JOB_SK").between(f"{ek.JOB_PENDING}#", f"{ek.JOB_PENDING}#{cutoff:012d}#~"),
                Limit=limit,
            )
            for item in response.get("Items", []):
                _, when, tenant_id, entity_id = str(item["JOB_SK"]).split("#", 3)
                due.append((when, tenant_id, entity_id))
        return [(t, e) for _, t, e in sorted(due)[:limit]]

    def oldest_due_purge_age(self, *, now: float | None = None) -> float:
        """Seconds the oldest due job has been waiting (0 when none): the stuck metric."""
        cutoff = now if now is not None else datetime.now(UTC).timestamp()
        oldest = None
        for shard in range(ek.SHARDS):
            items = (
                _control()
                .query(
                    IndexName=ek.JOB_INDEX,
                    KeyConditionExpression=Key("JOB_PK").eq(f"JOB#{shard:02d}")
                    & Key("JOB_SK").begins_with(f"{ek.JOB_PENDING}#"),
                    Limit=1,
                )
                .get("Items", [])
            )
            if items:
                when = int(str(items[0]["JOB_SK"]).split("#")[1])
                oldest = when if oldest is None else min(oldest, when)
        return max(0.0, cutoff - oldest) if oldest is not None else 0.0


# ---------------------------------------------------------------------------
# Pure helpers (no AWS) — folding and hashing the ledger
# ---------------------------------------------------------------------------


def fold_contributions(contributions: list[dict[str, Any]]) -> dict[str, Any]:
    """Sum a ledger into an aggregate.

    Pure, and separated from the write so it can be tested without DynamoDB — the
    fold is the part with the arithmetic, and "rerun replaces rather than doubles"
    is a claim about exactly this function plus the delete-superseded write above.
    """
    appearance_count = 0
    screen_time_ms = 0
    first_seen: str | None = None
    last_seen: str | None = None
    assets: set[str] = set()
    for row in contributions:
        appearance_count += _num(row.get("appearance_count"))
        screen_time_ms += _num(row.get("screen_time_ms"))
        asset_id = row.get("asset_id")
        if asset_id:
            assets.add(str(asset_id))
        row_first = str(row.get("first_seen_at") or "")
        row_last = str(row.get("last_seen_at") or "")
        if row_first and (first_seen is None or row_first < first_seen):
            first_seen = row_first
        if row_last and (last_seen is None or row_last > last_seen):
            last_seen = row_last
    return {
        "appearance_count": appearance_count,
        "total_screen_time_ms": screen_time_ms,
        "asset_count": len(assets),
        "first_seen_at": first_seen,
        "last_seen_at": last_seen,
        "contributions_hash": contributions_hash(contributions),
    }


def contributions_hash(contributions: list[dict[str, Any]]) -> str:
    """A stable fingerprint of the ledger rows an aggregate was folded from.

    Sorted by run id so two workers reading the same set agree regardless of query
    order, and covering the summed fields so a corrected contribution changes the
    hash even when the run set does not.
    """
    material = sorted(
        (
            str(row.get("run_id") or ""),
            _num(row.get("appearance_count")),
            _num(row.get("screen_time_ms")),
        )
        for row in contributions
    )
    return hashlib.sha256(json.dumps(material, separators=(",", ":")).encode()).hexdigest()


def _marshal(item: dict[str, Any]) -> dict[str, Any]:
    """Serialize a plain dict for a low-level ``transact_write_items`` call."""
    from boto3.dynamodb.types import TypeSerializer

    serializer = TypeSerializer()
    return {key: serializer.serialize(_decimalize(value)) for key, value in item.items()}


def _new_collection_item(
    tenant_id: str,
    collection_id: str,
    *,
    index_slug: str,
    display_name: str,
    is_default: bool,
    searchable: bool,
    created_by: dict[str, str] | None,
) -> dict[str, Any]:
    now = _now()
    item: dict[str, Any] = {
        "PK": _pk(tenant_id),
        "SK": keys.face_collection_sk(collection_id),
        "item_type": "face_collection",
        "tenant_id": tenant_id,
        "collection_id": collection_id,
        "index_slug": index_slug,
        "display_name": display_name or index_slug,
        "is_default": is_default,
        "searchable": searchable,
        "status": "provisioning",
        "face_count": 0,
        "created_at": now,
        "claimed_at": now,
        "created_by": created_by or {"principal": "system", "principal_type": "system"},
    }
    if is_default:
        item["custom_index_count"] = 0
    return item


def _normalize_collection_row(item: dict[str, Any]) -> dict[str, Any]:
    """Fill the tenant-face-indexes attributes on a row written before them existed.

    A legacy row is, by construction, the tenant's default: before this feature there
    was exactly one collection per tenant and it was un-suffixed. No migration write —
    the first PATCH persists them.
    """
    row = dict(item)
    row.setdefault("index_slug", "default")
    row.setdefault("is_default", row["index_slug"] == "default")
    row.setdefault("searchable", True)
    row.setdefault("display_name", row["index_slug"])
    if row.get("is_default"):
        row.setdefault("custom_index_count", 0)
        row["custom_index_count"] = _num(row.get("custom_index_count"))
    row["face_count"] = _num(row.get("face_count"))
    return row


def _collection_face_count_item(tenant_id: str, collection_id: str, delta: int) -> dict[str, Any]:
    """A transact item adjusting an index row's live-vector count."""
    return {
        "Update": {
            "TableName": _control().name,
            "Key": _marshal({"PK": _pk(tenant_id), "SK": keys.face_collection_sk(collection_id)}),
            "UpdateExpression": "ADD face_count :delta SET updated_at = :now",
            "ConditionExpression": "attribute_exists(SK)",
            "ExpressionAttributeValues": _marshal({":delta": delta, ":now": _now()}),
        }
    }


def _decrement_custom_count_item(tenant_id: str, default_collection_id: str) -> dict[str, Any]:
    """A transact item that gives one cap slot back, floored at zero."""
    return {
        "Update": {
            "TableName": _control().name,
            "Key": _marshal(
                {"PK": _pk(tenant_id), "SK": keys.face_collection_sk(default_collection_id)}
            ),
            "UpdateExpression": "SET custom_index_count = custom_index_count - :one, updated_at = :now",
            "ConditionExpression": "custom_index_count >= :one",
            "ExpressionAttributeValues": _marshal({":one": 1, ":now": _now()}),
        }
    }


def _decimalize(value: Any) -> Any:
    """DynamoDB rejects bare floats; booleans are ints and pass through unchanged."""
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, list):
        return [_decimalize(v) for v in value]
    if isinstance(value, dict):
        return {k: _decimalize(v) for k, v in value.items()}
    return value


def _face_pointer_item(
    tenant_id: str, collection_id: str, face_id: str, entity_id: str
) -> dict[str, Any]:
    return {
        "PK": _pk(tenant_id),
        "SK": keys.face_pointer_sk(collection_id, face_id),
        "item_type": "face_pointer",
        "tenant_id": tenant_id,
        "collection_id": collection_id,
        "rekognition_face_id": face_id,
        "entity_id": entity_id,
    }


def _face_member_item(tenant_id: str, collection_id: str, entity_id: str) -> dict[str, Any]:
    return {
        "PK": _pk(tenant_id),
        "SK": keys.face_member_sk(collection_id, entity_id),
        "item_type": "face_member",
        "tenant_id": tenant_id,
        "collection_id": collection_id,
        "entity_id": entity_id,
    }
