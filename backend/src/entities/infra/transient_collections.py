"""Entities-owned transient face collections.

New face code never creates a Rekognition collection outside the entities domain. A
pipeline node asks ``POST /entities/faces/transient-collections`` for an hour-scoped or
run-scoped collection; this module creates it, registers it in the runtime-resource
registry right after ``CreateCollection`` (AGENTS.md backend rule 17), and writes a
``TRANSIENTFACE#{collectionId}`` row on the reserved partition ``SYSTEM#TRANSIENTFACES``
so the sweeper can list every tenant's collections in one query. ``DELETE`` and the
sweeper's hour-aware rule delete the collection and deregister it.

Rows: ``{tenant_id, scope (hour|run), key, status (open|provisioning|closing|closed|reaped),
opened_at, last_used_at, provisioning_at?, prov_token?, closing_at?, close_token?, closed_at?,
arn}``.

A close is owned: :func:`begin_close` moves the row to ``closing`` with a fresh
``close_token`` (only from the status the closer read; a ``closing`` or ``provisioning`` row
only once its claim is older than :data:`STALE_CLAIM_SECONDS`), ``DeleteCollection`` runs,
and :func:`finish_close` moves the row on only while it still carries that token. A reopen
of a closed row first claims it as ``provisioning`` (``prov_token``), so no closer can
delete the new collection before the row is ``open``. ``open_collection`` and
``close_collection`` answer :class:`TransientCollectionBusy` (409, retry) while another
live close or create owns the row; the sweeper finishes abandoned claims.
"""

from __future__ import annotations

import logging
import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from domain.face_collection import build_transient_scoped_collection_id

from shared_utilities import entity_keys as ek

from . import identity_keys as keys
from .rekognition import RekognitionClient, environment, resource_prefix

logger = logging.getLogger(__name__)

OPEN = "open"
CLOSING = "closing"
PROVISIONING = "provisioning"
CLOSED = "closed"
REAPED = "reaped"

#: A ``closing`` or ``provisioning`` claim older than this was abandoned (the API Lambda
#: holding it died); a closer or the sweeper may take it over. Far above any request.
STALE_CLAIM_SECONDS = 900

#: The claim-time field of each claimed status.
_CLAIM_AT = {CLOSING: "closing_at", PROVISIONING: "provisioning_at"}

#: Attempts a close makes when its conditional ``begin_close`` loses to another writer.
_CLOSE_ATTEMPTS = 3

_resource: Any = None


class TransientKeyTaken(Exception):  # noqa: N818 - a refusal, not a bug
    """The derived id is held by another tenant's row (only through a hash collision)."""


class TransientCollectionNotFound(Exception):  # noqa: N818
    """No row for this collection in the caller's tenant."""


class TransientCollectionBusy(Exception):  # noqa: N818 - a refusal, not a bug
    """The collection is being deleted (row ``closing``); open it again after the close."""


def _dynamodb() -> Any:
    global _resource  # noqa: PLW0603
    if _resource is None:
        _resource = boto3.resource("dynamodb")
    return _resource


def _control() -> Any:
    return _dynamodb().Table(ek.control_table_name())


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _registry() -> Any | None:
    table_name = os.environ.get("ENTITIES_CONTROL_TABLE_NAME", "")
    if not table_name:
        return None
    from shared_utilities.runtime_registry import RuntimeResourceRegistry  # noqa: PLC0415

    return RuntimeResourceRegistry(table_name=table_name)


def register(tenant_id: str, collection_id: str, *, arn: str, scope: str, key: str) -> None:
    """Record the collection for teardown. Best effort: logged at ERROR, never raised."""
    try:
        from shared_utilities.runtime_registry import ResourceType  # noqa: PLC0415

        registry = _registry()
        if registry is None:
            logger.error("No control table configured; transient collection not registered")
            return
        registry.register(
            tenant_id=tenant_id,
            service="entities",
            resource_type=ResourceType.REKOGNITION_COLLECTION,
            physical_id=collection_id,
            arn=arn,
            parent_entity_id=key,
            extra={"scope": scope, "transient": True},
        )
    except Exception:  # noqa: BLE001 — registration must never fail the request
        logger.exception(
            "Could not register the transient face collection for teardown",
            extra={"collection_id": collection_id, "tenant_id": tenant_id},
        )


def deregister(tenant_id: str, collection_id: str) -> None:
    """Drop the teardown row once the collection is gone. Best effort."""
    try:
        from shared_utilities.runtime_registry import ResourceType  # noqa: PLC0415

        registry = _registry()
        if registry is None:
            return
        registry.deregister(
            tenant_id=tenant_id,
            service="entities",
            resource_type=ResourceType.REKOGNITION_COLLECTION,
            physical_id=collection_id,
        )
    except Exception:  # noqa: BLE001
        logger.exception(
            "Could not deregister the transient face collection",
            extra={"collection_id": collection_id, "tenant_id": tenant_id},
        )


def get_row(collection_id: str) -> dict[str, Any] | None:
    response = _control().get_item(
        Key={"PK": keys.transient_face_pk(), "SK": keys.transient_face_sk(collection_id)},
        ConsistentRead=True,
    )
    return response.get("Item")


def list_rows() -> dict[str, dict[str, Any]]:
    """Every transient row by collection id (paged; the sweeper's input)."""
    rows: dict[str, dict[str, Any]] = {}
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("PK").eq(keys.transient_face_pk())
        & Key("SK").begins_with(keys.TRANSIENTFACE)
    }
    while True:
        response = _control().query(**kwargs)
        for row in response.get("Items", []):
            rows[str(row["SK"])[len(keys.TRANSIENTFACE) :]] = row
        last = response.get("LastEvaluatedKey")
        if not last:
            return rows
        kwargs["ExclusiveStartKey"] = last


def _conditional_failed(exc: ClientError) -> bool:
    return exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def _key(collection_id: str) -> dict[str, str]:
    return {"PK": keys.transient_face_pk(), "SK": keys.transient_face_sk(collection_id)}


def stale_before(now: datetime | None = None) -> str:
    """The claim time before which a ``closing`` or ``provisioning`` claim is abandoned."""
    moment = now or datetime.now(UTC)
    return (moment - timedelta(seconds=STALE_CLAIM_SECONDS)).isoformat()


def is_stale_claim(row: dict[str, Any], *, now: datetime | None = None) -> bool:
    """Whether the row's ``closing``/``provisioning`` claim is older than the bound."""
    claimed = str(row.get(_CLAIM_AT.get(str(row.get("status") or ""), "")) or "")
    return not claimed or claimed < stale_before(now)


def begin_close(
    collection_id: str,
    *,
    expect_status: str,
    expect_last_used: str | None = None,
    now: datetime | None = None,
) -> str | None:
    """Claim the row for one close; returns the claim's token, or ``None``.

    Conditional on the status the closer read (and, for an idle reap, its
    ``last_used_at``). A ``closing`` or ``provisioning`` row is claimed only once its
    claim is stale (an abandoned close or create), so two live closers never both own
    the delete: the second is refused and answers busy.
    """
    token = uuid.uuid4().hex
    condition = "#s = :expect"
    values: dict[str, Any] = {
        ":expect": expect_status,
        ":closing": CLOSING,
        ":now": _now(),
        ":tok": token,
    }
    if expect_last_used is not None:
        condition += " AND last_used_at = :seen"
        values[":seen"] = expect_last_used
    claim_at = _CLAIM_AT.get(expect_status)
    names = {"#s": "status"}
    if claim_at:
        condition += " AND (attribute_not_exists(#ca) OR #ca < :stale)"
        names["#ca"] = claim_at
        values[":stale"] = stale_before(now)
    try:
        _control().update_item(
            Key=_key(collection_id),
            UpdateExpression="SET #s = :closing, closing_at = :now, close_token = :tok",
            ConditionExpression=condition,
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )
    except ClientError as exc:
        if _conditional_failed(exc):
            return None
        raise
    return token


def reserve_rowless(
    collection_id: str, tenant_id: str, *, now: datetime | None = None
) -> str | None:
    """The sweeper's claim on a rowless ``ft-`` collection it is about to delete.

    Writes a ``closing`` row with a fresh token only where no row exists, the same
    condition a first open's put needs, so exactly one of them wins: an open that wrote
    its row first keeps the collection (``None`` here), and an open after this reservation
    is refused as busy until :func:`finish_close` marks the row ``closed``.
    """
    token = uuid.uuid4().hex
    moment = (now or datetime.now(UTC)).isoformat()
    scope = collection_id.split("-ft-", 1)[-1].split("-", 1)[0]
    try:
        _control().put_item(
            Item={
                **_key(collection_id),
                "item_type": "transient_face_collection",
                "tenant_id": tenant_id,
                "scope": scope,
                "key": "",
                "status": CLOSING,
                "closing_at": moment,
                "close_token": token,
            },
            ConditionExpression="attribute_not_exists(SK)",
        )
    except ClientError as exc:
        if _conditional_failed(exc):
            return None
        raise
    return token


def finish_close(collection_id: str, status: str, token: str) -> bool:
    """Move the row this close owns (``closing`` with its token) to ``closed``/``reaped``."""
    try:
        _control().update_item(
            Key=_key(collection_id),
            UpdateExpression="SET #s = :s, closed_at = :now REMOVE close_token",
            ConditionExpression="#s = :closing AND close_token = :tok",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":s": status,
                ":closing": CLOSING,
                ":now": _now(),
                ":tok": token,
            },
        )
    except ClientError as exc:
        if _conditional_failed(exc):
            logger.warning(
                "A transient collection close lost its claim before it finished",
                extra={"collection_id": collection_id},
            )
            return False
        raise
    return True


def _claim_reopen(collection_id: str, expect_status: str) -> str | None:
    """Claim a closed or reaped row for a create (``provisioning``) before CreateCollection,
    so no closer can delete the new collection before the row says it is open."""
    token = uuid.uuid4().hex
    try:
        _control().update_item(
            Key=_key(collection_id),
            UpdateExpression="SET #s = :prov, provisioning_at = :now, prov_token = :tok",
            ConditionExpression="#s = :expect",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":prov": PROVISIONING,
                ":now": _now(),
                ":tok": token,
                ":expect": expect_status,
            },
        )
    except ClientError as exc:
        if _conditional_failed(exc):
            return None
        raise
    return token


def _release_reopen(collection_id: str, token: str, status: str) -> None:
    try:
        _control().update_item(
            Key=_key(collection_id),
            UpdateExpression="SET #s = :back REMOVE prov_token, provisioning_at",
            ConditionExpression="#s = :prov AND prov_token = :tok",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":back": status, ":prov": PROVISIONING, ":tok": token},
        )
    except ClientError as exc:
        if not _conditional_failed(exc):
            logger.exception(
                "Could not release a transient collection reopen claim",
                extra={"collection_id": collection_id},
            )


def release_reservation(collection_id: str, token: str) -> bool:
    """Remove the sweeper's rowless reservation once its delete is done, so the key is
    rowless again (any later open takes the new-row path, whatever the reservation's
    tenant). Conditional on the reservation's token."""
    try:
        _control().delete_item(
            Key=_key(collection_id),
            ConditionExpression="#s = :closing AND close_token = :tok",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":closing": CLOSING, ":tok": token},
        )
    except ClientError as exc:
        if _conditional_failed(exc):
            return False
        raise
    return True


def delete_terminal_row(collection_id: str, status: str, closed_at: str) -> bool:
    """Drop a ``closed``/``reaped`` row whose collection is gone, unless it changed since
    the sweeper read it (a reopen), so the row inventory tracks live keys only."""
    try:
        _control().delete_item(
            Key=_key(collection_id),
            ConditionExpression="#s = :s AND closed_at = :c",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":s": status, ":c": closed_at},
        )
    except ClientError as exc:
        if _conditional_failed(exc):
            return False
        raise
    return True


def open_collection(
    tenant_id: str, scope: str, key: str, *, rekognition: RekognitionClient | None = None
) -> dict[str, Any]:
    """Create (or touch) the tenant's transient collection for (scope, key).

    Returns ``{collectionId, created}``. Raises :class:`TransientKeyTaken` when a row for
    the derived id belongs to another tenant (logged at ERROR; no id is returned), and
    :class:`TransientCollectionBusy` while a close or another create owns the row.
    """
    collection_id = build_transient_scoped_collection_id(
        resource_prefix(), environment(), tenant_id, scope, key
    )
    row = get_row(collection_id)
    now = _now()
    reopen_token: str | None = None
    if row is not None:
        if str(row.get("tenant_id") or "") != tenant_id:
            logger.error(
                "A transient collection id is held by another tenant's row",
                extra={"collection_id": collection_id, "tenant_id": tenant_id},
            )
            raise TransientKeyTaken(collection_id)
        status = str(row.get("status") or "")
        if status == OPEN:
            try:
                # Conditional: a close that began since the read must not be handed back.
                _control().update_item(
                    Key=_key(collection_id),
                    UpdateExpression="SET last_used_at = :now",
                    ConditionExpression="#s = :open",
                    ExpressionAttributeNames={"#s": "status"},
                    ExpressionAttributeValues={":now": now, ":open": OPEN},
                )
            except ClientError as exc:
                if _conditional_failed(exc):
                    raise TransientCollectionBusy(collection_id) from exc
                raise
            return {"collectionId": collection_id, "created": False}
        if status not in (CLOSED, REAPED):
            raise TransientCollectionBusy(collection_id)  # closing or provisioning
        reopen_token = _claim_reopen(collection_id, status)
        if reopen_token is None:
            raise TransientCollectionBusy(collection_id)

    client = rekognition or RekognitionClient()
    try:
        created = client.create_collection(collection_id)
    except Exception:
        if reopen_token is not None:
            # Give the claim back so a retry is not answered busy for the stale window.
            # Conditional on this attempt's token; an uncertain outcome is still
            # reconciled by the sweeper (a listed collection under a closed row).
            _release_reopen(collection_id, reopen_token, str(row.get("status")))
        raise
    # Registered right after CreateCollection, before the row is open: a row write that
    # fails leaves a registered collection the sweeper reaps (rowless after 1 h, or a
    # stale provisioning claim).
    register(tenant_id, collection_id, arn=created.get("arn", ""), scope=scope, key=key)
    if reopen_token is not None:
        try:
            _control().update_item(
                Key=_key(collection_id),
                UpdateExpression=(
                    "SET #s = :open, arn = :arn, opened_at = :now, last_used_at = :now, "
                    "#sc = :scope, #k = :key "
                    "REMOVE prov_token, provisioning_at, close_token, closing_at, closed_at"
                ),
                ConditionExpression="#s = :prov AND prov_token = :tok",
                ExpressionAttributeNames={"#s": "status", "#sc": "scope", "#k": "key"},
                ExpressionAttributeValues={
                    ":open": OPEN,
                    ":arn": created.get("arn", ""),
                    ":now": now,
                    ":scope": scope,
                    ":key": key,
                    ":prov": PROVISIONING,
                    ":tok": reopen_token,
                },
            )
        except ClientError as exc:
            if _conditional_failed(exc):
                # The claim went stale and the sweeper took it over; its delete follows.
                raise TransientCollectionBusy(collection_id) from exc
            raise
        return {"collectionId": collection_id, "created": True}

    item = {
        "PK": keys.transient_face_pk(),
        "SK": keys.transient_face_sk(collection_id),
        "item_type": "transient_face_collection",
        "tenant_id": tenant_id,
        "scope": scope,
        "key": key,
        "status": OPEN,
        "arn": created.get("arn", ""),
        "opened_at": now,
        "last_used_at": now,
    }
    try:
        # Only where no row exists: a closed row is reopened through its claim above, and
        # another tenant's row (a hash collision) must never be overwritten.
        _control().put_item(Item=item, ConditionExpression="attribute_not_exists(SK)")
    except ClientError as exc:
        if _conditional_failed(exc):
            current = get_row(collection_id) or {}
            if str(current.get("tenant_id") or "") != tenant_id:
                raise TransientKeyTaken(collection_id) from exc
            if str(current.get("status") or "") == OPEN:
                # A concurrent first open of the same key won; CreateCollection converged.
                return {"collectionId": collection_id, "created": False}
            raise TransientCollectionBusy(collection_id) from exc
        raise
    return {"collectionId": collection_id, "created": True}


def close_collection(
    tenant_id: str, collection_id: str, *, rekognition: RekognitionClient | None = None
) -> bool:
    """Delete the caller's transient collection (a missing one is success), deregister it
    and mark the row closed, under one close claim. Raises
    :class:`TransientCollectionNotFound` for another tenant's row or no row, and
    :class:`TransientCollectionBusy` while a live close or create owns the row."""
    token: str | None = None
    for _ in range(_CLOSE_ATTEMPTS):
        row = get_row(collection_id)
        if row is None or str(row.get("tenant_id") or "") != tenant_id:
            raise TransientCollectionNotFound(collection_id)
        status = str(row.get("status") or "")
        if status in _CLAIM_AT and not is_stale_claim(row):
            raise TransientCollectionBusy(collection_id)
        token = begin_close(collection_id, expect_status=status)
        if token is not None:
            break
    if token is None:
        raise TransientCollectionBusy(collection_id)
    existed = (rekognition or RekognitionClient()).delete_collection(collection_id)
    deregister(tenant_id, collection_id)
    finish_close(collection_id, CLOSED, token)
    return existed
