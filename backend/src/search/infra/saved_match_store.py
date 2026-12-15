"""DynamoDB store of saved matches: the source of truth the percolator index is rebuilt from.

**Search owns this table** (``search-saved-matches``, created in ``SearchServiceStack``).
Collections keeps its own rule rows; this table holds the rule document Search validated and the
version it was registered at, so every saved match can be re-created from Search's own data and
no call back to Collections is needed. A percolator document is a derived copy: the query depends
on the compiler and the mapping, both of which change, while the rule document does not.

    PK = TENANT#{tenant_id}   SK = SAVEDMATCH#{owner_ref}   the saved match
    PK = TENANT#{tenant_id}   SK = SAVEDMATCHCOUNT          how many the tenant holds
    PK = TENANT#{tenant_id}   SK = SAVEDMATCHSETTINGS       the tenant's own limit, when set

The count row is what makes the per-tenant limit exact under concurrent registrations: a new
saved match is written in one transaction with the count's conditional increment, so two requests
cannot both take the last slot, and a repeat or an update of an existing row never moves it.

The table stream drives the percolator index (``workers/register_saved_match``), so a
registration is durable the moment this write succeeds and the index follows it.
"""

from __future__ import annotations

import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from boto3.dynamodb.conditions import Key
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import ClientError
from domain.saved_match import (
    DEFAULT_TENANT_LIMIT,
    SavedMatchLimitExceeded,
    SavedMatchRecord,
    SavedMatchVersionConflict,
)

logger = Logger(child=True)

TABLE_ENV_VAR = "SEARCH_SAVED_MATCHES_TABLE_NAME"
LIMIT_ENV_VAR = "SEARCH_SAVED_MATCH_TENANT_LIMIT"

SK_PREFIX = "SAVEDMATCH#"
SK_COUNT = "SAVEDMATCHCOUNT"
#: The tenant's settings row. Not ``SAVEDMATCH#``-prefixed, so the registrar's stream filter
#: (rows whose ``SK`` begins ``SAVEDMATCH#``) never sees it.
SK_SETTINGS = "SAVEDMATCHSETTINGS"

#: Registering races on one row (two writers on the same ownerRef) retry this often.
_ATTEMPTS = 3

_serializer = TypeSerializer()
_deserializer = TypeDeserializer()
_resource = None
_client = None


def _table():
    global _resource
    if _resource is None:
        _resource = boto3.resource("dynamodb")
    return _resource.Table(os.environ.get(TABLE_ENV_VAR, ""))


def _ll_client():
    global _client
    if _client is None:
        _client = boto3.client("dynamodb")
    return _client


def pk(tenant_id: str) -> str:
    # Tenant partitioning is mandatory; this is the only place the key is built.
    return f"TENANT#{tenant_id}"


def sk(owner_ref: str) -> str:
    return f"{SK_PREFIX}{owner_ref}"


def default_limit() -> int:
    """Saved matches one tenant may hold by default: the deployment setting, else 500."""
    raw = os.environ.get(LIMIT_ENV_VAR, "")
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_TENANT_LIMIT
    return value if value > 0 else DEFAULT_TENANT_LIMIT


def tenant_limit(tenant_id: str | None = None) -> int:
    """Saved matches ``tenant_id`` may hold: its own setting when it has one, else the default.

    The override is a row of this table (``SK = SAVEDMATCHSETTINGS``, attribute
    ``saved_match_limit``), set with :func:`set_tenant_limit`. A missing, unreadable or
    non-positive value falls back to :func:`default_limit`, so a bad row never blocks
    registration.
    """
    if tenant_id is None:
        return default_limit()
    item = (
        _table()
        .get_item(Key={"PK": pk(tenant_id), "SK": SK_SETTINGS}, ConsistentRead=True)
        .get("Item")
    )
    try:
        value = int((item or {}).get("saved_match_limit", 0))
    except (TypeError, ValueError):
        return default_limit()
    return value if value > 0 else default_limit()


def set_tenant_limit(tenant_id: str, limit: int | None) -> None:
    """Set (or with ``None`` clear) the tenant's own saved-match limit.

    Lowering the limit below the number a tenant holds removes nothing: the tenant keeps what
    it has, may update or delete it, and cannot add until it is under the new limit.

    Raises:
        ValueError: ``limit`` is not a positive integer.
    """
    table = _table()
    key = {"PK": pk(tenant_id), "SK": SK_SETTINGS}
    if limit is None:
        table.delete_item(Key=key)
        return
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("The saved-match limit must be a positive integer.")
    table.put_item(Item={**key, "tenant_id": tenant_id, "saved_match_limit": limit})


def count(tenant_id: str) -> int:
    """How many saved matches the tenant holds, from its count row (0 when it has none).

    Eventually consistent: the evaluator uses it only to skip a tenant that has none, and a
    saved match registered a moment ago is not in the percolator index yet anyway.
    """
    item = (
        _table()
        .get_item(Key={"PK": pk(tenant_id), "SK": SK_COUNT}, ConsistentRead=False)
        .get("Item")
    )
    return max(0, int((item or {}).get("saved_match_count", 0)))


def _marshal(item: dict[str, Any]) -> dict[str, Any]:
    return {key: _serializer.serialize(value) for key, value in item.items()}


def _marshal_values(values: dict[str, Any]) -> dict[str, Any]:
    return _marshal(values)


def to_record(item: dict[str, Any]) -> SavedMatchRecord:
    """The record of a table item (a resource-style item or a decoded stream image)."""
    return SavedMatchRecord(
        tenant_id=str(item["tenant_id"]),
        owner_ref=str(item["owner_ref"]),
        saved_match_id=str(item["saved_match_id"]),
        target=str(item["target"]),
        saved_match_version=int(item["saved_match_version"]),
        rule_json=str(item["rule_json"]),
        failure_reason=str(item["failure_reason"]) if item.get("failure_reason") else None,
        failed_fields=tuple(str(f) for f in item.get("failed_fields") or ()),
    )


def from_stream_image(image: dict[str, Any]) -> dict[str, Any]:
    """A DynamoDB stream image (typed attribute values) as plain Python values."""
    return {key: _deserializer.deserialize(value) for key, value in image.items()}


def _item(record: SavedMatchRecord, now: str) -> dict[str, Any]:
    return {
        "PK": pk(record.tenant_id),
        "SK": sk(record.owner_ref),
        "tenant_id": record.tenant_id,
        "owner_ref": record.owner_ref,
        "saved_match_id": record.saved_match_id,
        "target": record.target,
        "saved_match_version": record.saved_match_version,
        "rule_json": record.rule_json,
        "updated_at": now,
    }


def get(tenant_id: str, owner_ref: str) -> SavedMatchRecord | None:
    """The stored saved match, read consistently, or ``None``."""
    response = _table().get_item(
        Key={"PK": pk(tenant_id), "SK": sk(owner_ref)}, ConsistentRead=True
    )
    item = response.get("Item")
    return to_record(item) if item else None


def mark_failed(record: SavedMatchRecord, reason: str, fields: tuple[str, ...], now: str) -> bool:
    """Record that the stored rule no longer validates. ``True`` only at the transition.

    Conditional on the row still being ``record``'s version and not already failed, so the
    caller logs and announces the failure once. ``False`` when it was already failed or a newer
    version replaced the row. A new version is a whole-row write, which clears the failure.
    """
    try:
        _table().update_item(
            Key={"PK": pk(record.tenant_id), "SK": sk(record.owner_ref)},
            UpdateExpression=(
                "SET failure_reason = :reason, failed_fields = :fields, failed_at = :now"
            ),
            ConditionExpression=(
                "saved_match_version = :version AND attribute_not_exists(failure_reason)"
            ),
            ExpressionAttributeValues={
                ":reason": reason,
                ":fields": list(fields),
                ":now": now,
                ":version": record.saved_match_version,
            },
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise
    return True


def list_for_tenant(tenant_id: str) -> list[SavedMatchRecord]:
    """Every saved match of the tenant, read consistently. At most the tenant's limit."""
    table = _table()
    records: list[SavedMatchRecord] = []
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("PK").eq(pk(tenant_id)) & Key("SK").begins_with(SK_PREFIX),
        "ConsistentRead": True,
    }
    while True:
        page = table.query(**kwargs)
        records.extend(to_record(item) for item in page.get("Items", []))
        if "LastEvaluatedKey" not in page:
            return records
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _cancel_codes(exc: ClientError) -> list[str | None]:
    return [r.get("Code") for r in exc.response.get("CancellationReasons", []) or []]


def put(record: SavedMatchRecord, now: str, *, limit: int | None = None) -> bool:
    """Store ``record``. ``True`` when it changed the table, ``False`` for an exact repeat.

    Raises:
        SavedMatchVersionConflict: the stored version is higher, or equal with another rule.
        SavedMatchLimitExceeded: a new saved match would take the tenant past ``limit``.
    """
    table = _table()
    for _ in range(_ATTEMPTS):
        stored = get(record.tenant_id, record.owner_ref)
        if stored is not None:
            if stored.saved_match_version == record.saved_match_version:
                if stored.rule_json == record.rule_json and stored.target == record.target:
                    return False
                raise SavedMatchVersionConflict(
                    "This version is already registered with a different rule.",
                    stored.saved_match_version,
                )
            if stored.saved_match_version > record.saved_match_version:
                raise SavedMatchVersionConflict(
                    "A newer version of this saved match is already registered.",
                    stored.saved_match_version,
                )
            try:
                table.put_item(
                    Item=_item(record, now),
                    ConditionExpression="saved_match_version = :stored",
                    ExpressionAttributeValues={":stored": stored.saved_match_version},
                )
            except ClientError as exc:
                if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                    continue
                raise
            return True
        if limit is None:
            limit = tenant_limit(record.tenant_id)
        try:
            _ll_client().transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": table.name,
                            "Item": _marshal(_item(record, now)),
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    },
                    {
                        "Update": {
                            "TableName": table.name,
                            "Key": _marshal({"PK": pk(record.tenant_id), "SK": SK_COUNT}),
                            "UpdateExpression": "ADD saved_match_count :one",
                            "ConditionExpression": (
                                "attribute_not_exists(saved_match_count)"
                                " OR saved_match_count < :limit"
                            ),
                            "ExpressionAttributeValues": _marshal_values(
                                {":one": 1, ":limit": limit}
                            ),
                        }
                    },
                ]
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "TransactionCanceledException":
                raise
            codes = _cancel_codes(exc)
            if len(codes) > 1 and codes[1] == "ConditionalCheckFailed":
                raise SavedMatchLimitExceeded(limit) from exc
            if codes and codes[0] == "ConditionalCheckFailed":
                continue
            raise
        return True
    raise SavedMatchVersionConflict("The saved match changed while it was being stored.", 0)


def delete(tenant_id: str, owner_ref: str) -> SavedMatchRecord | None:
    """Remove a saved match and free its slot. Returns what was removed, or ``None``."""
    table = _table()
    for _ in range(_ATTEMPTS):
        stored = get(tenant_id, owner_ref)
        if stored is None:
            return None
        try:
            _ll_client().transact_write_items(
                TransactItems=[
                    {
                        "Delete": {
                            "TableName": table.name,
                            "Key": _marshal({"PK": pk(tenant_id), "SK": sk(owner_ref)}),
                            "ConditionExpression": "attribute_exists(PK)",
                        }
                    },
                    {
                        "Update": {
                            "TableName": table.name,
                            "Key": _marshal({"PK": pk(tenant_id), "SK": SK_COUNT}),
                            "UpdateExpression": "ADD saved_match_count :minus",
                            "ConditionExpression": "saved_match_count > :zero",
                            "ExpressionAttributeValues": _marshal_values(
                                {":minus": -1, ":zero": 0}
                            ),
                        }
                    },
                ]
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "TransactionCanceledException":
                raise
            codes = _cancel_codes(exc)
            if codes and codes[0] == "ConditionalCheckFailed":
                return None
            # The count row is absent or already zero: the row still has to go.
            logger.warning(
                "Saved match count out of step with its rows; deleting the row alone",
                extra={"tenant_id": tenant_id, "owner_ref": owner_ref},
            )
            table.delete_item(Key={"PK": pk(tenant_id), "SK": sk(owner_ref)})
        return stored
    return None
