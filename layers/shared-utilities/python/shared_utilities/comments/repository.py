"""Subject-agnostic DynamoDB repository for comments.

Comments are **co-located in the OWNING aggregate's own partition** — for an asset
and for every asset segment of it that is ``TENANT#{t}#ASSET#{assetId}`` — so the
asset's whole chronological thread is a single-partition ``Query`` on the
``COMMENT#`` sort-key range, alongside the subject itself (best latency).

A per-SUBJECT thread (one segment's comments) is a query on the host table's
overloaded, sparse ``GSI1``: comment rows project ``GSI1PK = TENANT#{t}#CSUBJ#{subject_key}``
and ``GSI1SK = COMMENT#{createdAt}#{commentId}``, so listing, finding and counting one
subject's comments is one indexed query rather than a partition scan. No new table
or index: ``GSI1`` already exists on every host table that hosts comments, and the
``CSUBJ#`` namespace keeps these rows apart from the host's own projections.

Subject-generic via an injected ``partition_key(tenant_id, owner_id) -> str`` and
``index_name`` supplied by the hosting domain. Every partition key begins
``TENANT#{t}#`` by construction, so a query is inherently tenant-isolated.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key

from shared_utilities.comments.models import COMMENT_ENTITY_TYPE, Comment

#: Sort-key prefix for comment rows within an owner partition.
_COMMENT_SK_PREFIX = "COMMENT#"
#: Sort-key prefix for idempotency markers (never matches ``COMMENT#``, so lists and
#: counts ignore them).
_IDEM_SK_PREFIX = "IDEM#"
#: Overloaded-index partition namespace for per-subject threads.
_SUBJECT_INDEX_NS = "CSUBJ#"

# Reused across warm invocations.
_dynamodb: Any = None


def _resource() -> Any:
    global _dynamodb
    if _dynamodb is None:
        _dynamodb = boto3.resource("dynamodb")
    return _dynamodb


def comment_sk(created_at: str, comment_id: str) -> str:
    """Chronological sort key for a comment row within its owner partition."""
    return f"{_COMMENT_SK_PREFIX}{created_at}#{comment_id}"


def subject_index_pk(tenant_id: str, subject_key: str) -> str:
    """``GSI1PK`` of a comment row: the per-subject thread partition."""
    return f"TENANT#{tenant_id}#{_SUBJECT_INDEX_NS}{subject_key}"


#: A host-supplied partition-key builder: ``(tenant_id, owner_id) -> PK``.
PartitionKeyFn = Callable[[str, str], str]


class CommentRepository:
    """Subject-keyed comment store over the host aggregate's table + partition.

    Args:
        table_name: the host domain's table (assets table for asset comments).
        partition_key: ``(tenant_id, owner_id) -> PK`` from the host domain, where
            ``owner_id`` is the owning aggregate's id (the asset for asset and
            asset-segment subjects).
        index_name: the host table's overloaded GSI the per-subject rows project into.
        dynamodb_resource: injectable for tests.
    """

    def __init__(
        self,
        table_name: str,
        partition_key: PartitionKeyFn,
        *,
        index_name: str = "GSI1",
        dynamodb_resource: Any = None,
    ) -> None:
        self._table_name = table_name
        self._partition_key = partition_key
        self._index_name = index_name
        self._dynamodb = dynamodb_resource
        self._table: Any = None

    @property
    def table(self) -> Any:
        if self._table is None:
            self._table = (self._dynamodb or _resource()).Table(self._table_name)
        return self._table

    def _pk(self, tenant_id: str, owner_id: str) -> str:
        return self._partition_key(tenant_id, owner_id)

    def _item(self, comment: Comment, owner_id: str) -> dict[str, Any]:
        return {
            "PK": self._pk(comment.tenant_id, owner_id),
            "SK": comment_sk(comment.created_at, comment.comment_id),
            "GSI1PK": subject_index_pk(comment.tenant_id, comment.subject_key),
            "GSI1SK": comment_sk(comment.created_at, comment.comment_id),
            "entity_type": COMMENT_ENTITY_TYPE,
            # DynamoDB has no float type: a region subject's box (and any fractional
            # rational) must travel as Decimal, or PutItem raises before the write.
            **json.loads(comment.model_dump_json(exclude_none=True), parse_float=Decimal),
        }

    @staticmethod
    def _parse(item: dict[str, Any]) -> Comment:
        return Comment.model_validate(
            {k: v for k, v in item.items() if k not in ("PK", "SK", "GSI1PK", "GSI1SK")}
        )

    # ------------------------------------------------------------------ writes
    def put(self, comment: Comment, *, owner_id: str) -> Comment:
        """Create or overwrite a comment item (single ``PutItem``)."""
        self.table.put_item(Item=self._item(comment, owner_id))
        return comment

    def put_idempotent(
        self, comment: Comment, *, owner_id: str, idem_hash: str
    ) -> tuple[Comment, bool]:
        """Write the comment and its idempotency marker in ONE conditional transaction.

        The marker put carries ``attribute_not_exists(PK)``, so of two concurrent calls with
        the same key exactly one commits. Returns ``(comment, True)`` for the winner and
        ``(first_comment, False)`` for a replay or a loser.
        """
        pk = self._pk(comment.tenant_id, owner_id)
        marker = {
            "PK": pk,
            "SK": _IDEM_SK_PREFIX + idem_hash,
            "entity_type": "COMMENT_IDEMPOTENCY",
            "comment_id": comment.comment_id,
            "created_at": comment.created_at,
        }
        client = self.table.meta.client
        try:
            client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._table_name,
                            "Item": marker,
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    },
                    {
                        "Put": {
                            "TableName": self._table_name,
                            "Item": self._item(comment, owner_id),
                        }
                    },
                ]
            )
            return comment, True
        except client.exceptions.TransactionCanceledException:
            # Lost the race (condition failed) or hit a transient conflict with the winner:
            # the winner's marker becomes readable within moments.
            for _ in range(5):
                first = self.find_idempotent(comment.tenant_id, owner_id, idem_hash)
                if first is not None:
                    return first, False
                time.sleep(0.05)
            raise

    def find_idempotent(self, tenant_id: str, owner_id: str, idem_hash: str) -> Comment | None:
        """The first comment written under this key, or ``None`` (strongly consistent)."""
        resp = self.table.get_item(
            Key={"PK": self._pk(tenant_id, owner_id), "SK": _IDEM_SK_PREFIX + idem_hash},
            ConsistentRead=True,
        )
        marker = resp.get("Item")
        if not marker:
            return None
        row = self.table.get_item(
            Key={
                "PK": self._pk(tenant_id, owner_id),
                "SK": comment_sk(marker["created_at"], marker["comment_id"]),
            },
            ConsistentRead=True,
        ).get("Item")
        if row:
            return self._parse(row)
        # The comment was deleted: drop the stale marker so the key can be used again.
        self.table.delete_item(
            Key={"PK": self._pk(tenant_id, owner_id), "SK": _IDEM_SK_PREFIX + idem_hash}
        )
        return None

    def tombstone(self, comment: Comment, *, owner_id: str, now_iso: str) -> Comment:
        """Replace a comment with its tombstone (deleted, body blanked)."""
        stone = comment.as_tombstone(now_iso=now_iso)
        self.table.put_item(Item=self._item(stone, owner_id))
        return stone

    def delete(self, tenant_id: str, owner_id: str, created_at: str, comment_id: str) -> None:
        """Hard-delete a comment row (used for leaf comments with no replies)."""
        self.table.delete_item(
            Key={
                "PK": self._pk(tenant_id, owner_id),
                "SK": comment_sk(created_at, comment_id),
            }
        )

    # ------------------------------------------------------------------ reads
    def _paginate(self, kwargs: dict[str, Any]) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        while True:
            resp = self.table.query(**kwargs)
            items.extend(resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return items

    def list_for_owner(self, tenant_id: str, owner_id: str) -> list[Comment]:
        """Every comment on the owning aggregate (all subjects), chronological."""
        pk = self._pk(tenant_id, owner_id)
        return [
            self._parse(i)
            for i in self._paginate(
                {
                    "KeyConditionExpression": Key("PK").eq(pk)
                    & Key("SK").begins_with(_COMMENT_SK_PREFIX),
                }
            )
        ]

    def list(self, tenant_id: str, subject_key: str) -> list[Comment]:
        """One subject's comments, chronological — a single indexed query."""
        return [
            self._parse(i)
            for i in self._paginate(
                {
                    "IndexName": self._index_name,
                    "KeyConditionExpression": Key("GSI1PK").eq(
                        subject_index_pk(tenant_id, subject_key)
                    ),
                }
            )
        ]

    def find(self, tenant_id: str, subject_key: str, comment_id: str) -> Comment | None:
        """Find a comment by id within its subject thread (edit/delete/reply).

        Walks the subject's indexed range (bounded by ``MAX_COMMENTS_PER_SUBJECT``)
        and matches on ``comment_id``.
        """
        for c in self.list(tenant_id, subject_key):
            if c.comment_id == comment_id:
                return c
        return None

    def _count(self, kwargs: dict[str, Any]) -> int:
        total = 0
        kwargs["Select"] = "COUNT"
        while True:
            resp = self.table.query(**kwargs)
            total += resp.get("Count", 0)
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return total

    def count(self, tenant_id: str, subject_key: str) -> int:
        """One subject's comment count (for ``MAX_COMMENTS_PER_SUBJECT``)."""
        return self._count(
            {
                "IndexName": self._index_name,
                "KeyConditionExpression": Key("GSI1PK").eq(
                    subject_index_pk(tenant_id, subject_key)
                ),
            }
        )

    def count_for_owner(self, tenant_id: str, owner_id: str) -> int:
        """The owning aggregate's comment count across subjects (``MAX_COMMENTS_PER_ASSET``)."""
        return self._count(
            {
                "KeyConditionExpression": Key("PK").eq(self._pk(tenant_id, owner_id))
                & Key("SK").begins_with(_COMMENT_SK_PREFIX),
            }
        )
