"""The per-document match state: which saved matches each document last satisfied.

**Search owns this table** (``search-saved-match-state``, created in ``SearchServiceStack``).
The match worker compares what a document satisfies now with this record and emits only the
difference, so a metadata edit that changes nothing a rule tests is silent.

    PK = TENANT#{tenant_id}   SK = DOC#{kind}#{document_id}

==============  ==================================================================
``doc_seq``     The sequence of the document version last evaluated (the external
                version of its index write). A document event older than this is
                ignored.
``matched``     ``{saved_match_id: {"owner_ref": ..., "version": n}}``: the saved
                matches that document satisfied at that evaluation, with the version
                each had.
``updated_at``  When the row was written.
==============  ==================================================================

The write is conditional on ``doc_seq`` not going backwards, so two workers racing on one
document cannot leave an older evaluation on top of a newer one.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

import boto3
from botocore.exceptions import ClientError

TABLE_ENV_VAR = "SEARCH_SAVED_MATCH_STATE_TABLE_NAME"

_resource = None


def _table():
    global _resource
    if _resource is None:
        _resource = boto3.resource("dynamodb")
    return _resource.Table(os.environ.get(TABLE_ENV_VAR, ""))


def pk(tenant_id: str) -> str:
    # Tenant partitioning is mandatory; this is the only place the key is built.
    return f"TENANT#{tenant_id}"


def sk(kind: str, document_id: str) -> str:
    return f"DOC#{kind}#{document_id}"


@dataclass(frozen=True)
class MatchedSavedMatch:
    """A saved match a document satisfied: its owner and the version evaluated."""

    owner_ref: str
    version: int


@dataclass(frozen=True)
class DocumentMatchState:
    """What one document last satisfied."""

    doc_seq: int
    matched: dict[str, MatchedSavedMatch] = field(default_factory=dict)


def _decode(item: dict[str, Any]) -> DocumentMatchState:
    matched = {
        str(saved_match_id): MatchedSavedMatch(str(entry["owner_ref"]), int(entry["version"]))
        for saved_match_id, entry in (item.get("matched") or {}).items()
    }
    return DocumentMatchState(doc_seq=int(item["doc_seq"]), matched=matched)


def get(tenant_id: str, kind: str, document_id: str) -> DocumentMatchState | None:
    """The document's state, read consistently, or ``None`` when it has none."""
    item = (
        _table()
        .get_item(Key={"PK": pk(tenant_id), "SK": sk(kind, document_id)}, ConsistentRead=True)
        .get("Item")
    )
    return _decode(item) if item else None


def put(
    tenant_id: str,
    kind: str,
    document_id: str,
    state: DocumentMatchState,
    now: str,
) -> bool:
    """Store the state. ``False`` when a newer evaluation (higher ``doc_seq``) already holds it."""
    try:
        _table().put_item(
            Item={
                "PK": pk(tenant_id),
                "SK": sk(kind, document_id),
                "tenant_id": tenant_id,
                "document_kind": kind,
                "document_id": document_id,
                "doc_seq": state.doc_seq,
                "matched": {
                    saved_match_id: {"owner_ref": entry.owner_ref, "version": entry.version}
                    for saved_match_id, entry in state.matched.items()
                },
                "updated_at": now,
            },
            ConditionExpression="attribute_not_exists(PK) OR doc_seq <= :seq",
            ExpressionAttributeValues={":seq": state.doc_seq},
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise
    return True


def delete(tenant_id: str, kind: str, document_id: str, *, up_to_seq: int) -> bool:
    """Clear the state, unless a newer evaluation (higher ``doc_seq``) holds it.

    ``False`` when nothing was cleared because the stored state is newer than ``up_to_seq``.
    A missing row counts as cleared.
    """
    try:
        _table().delete_item(
            Key={"PK": pk(tenant_id), "SK": sk(kind, document_id)},
            ConditionExpression="attribute_not_exists(PK) OR doc_seq <= :seq",
            ExpressionAttributeValues={":seq": up_to_seq},
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise
    return True


def record_match(
    tenant_id: str,
    kind: str,
    document_id: str,
    saved_match_id: str,
    entry: MatchedSavedMatch,
    doc_seq: int,
    now: str,
) -> bool:
    """Add one saved match to the document's state, leaving its other matches as they are.

    For the backfill, which learns of one match at a time while the match worker may be
    writing the same row. The write touches only ``matched.{saved_match_id}`` and never moves
    ``doc_seq`` backwards, so it cannot overwrite what the worker recorded. ``False`` when a
    newer evaluation (higher ``doc_seq``) holds the row: the document has been evaluated since
    the backfill read it, and that evaluation is the truth about the match.
    """
    key = {"PK": pk(tenant_id), "SK": sk(kind, document_id)}
    value = {"owner_ref": entry.owner_ref, "version": entry.version}
    table = _table()
    # Two attempts: the row may be created by the worker between our failed update and put.
    for _ in range(2):
        try:
            table.update_item(
                Key=key,
                UpdateExpression=("SET matched.#sm = :entry, doc_seq = :seq, updated_at = :now"),
                ConditionExpression="attribute_exists(PK) AND doc_seq <= :seq",
                ExpressionAttributeNames={"#sm": saved_match_id},
                ExpressionAttributeValues={":entry": value, ":seq": doc_seq, ":now": now},
            )
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
        try:
            table.put_item(
                Item={
                    **key,
                    "tenant_id": tenant_id,
                    "document_kind": kind,
                    "document_id": document_id,
                    "doc_seq": doc_seq,
                    "matched": {saved_match_id: value},
                    "updated_at": now,
                },
                ConditionExpression="attribute_not_exists(PK)",
            )
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
    return False
