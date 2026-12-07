"""Collections repository — DynamoDB single-table access.

Key patterns (authoritative — must match
``backend/src/auth/custom_authorizer/resource_attributes.py`` so Cedar can
resolve the same row):

    Core row      PK=TENANT#{t}#COLLECTION#{id}       SK=META#CORE
    Item          PK=TENANT#{t}#COLLECTION#{id}       SK=ITEM#{ref_key}
    Rule          PK=TENANT#{t}#COLLECTION#{id}       SK=RULE#{ruleId}
    Exclusion     PK=TENANT#{t}#COLLECTION#{id}       SK=EXCLUSION#{ref_key}
    Favorite      PK=TENANT#{t}#USER#{userId}         SK=FAVORITE#COLLECTION#{id}
    Type          PK=TENANT#{t}#COLLECTION_TYPE#{id}  SK=META#CORE
    GSI4 — the table's ONE index, overloaded for two disjoint lookups:
      asset → items         GSI4PK=TENANT#{t}#ASSET#{a}    GSI4SK=COLLECTION#{id}#ITEM#{ref_key}
                            (on ITEM# rows; purge cleanup)
      parent → children     GSI4PK=TENANT#{t}#PARENT#{p}   GSI4SK=COLLECTION#{id}
                            (on META#CORE rows; sibling name-uniqueness +
                             cascade delete; root uses the PARENT#ROOT sentinel)

    A second index is unnecessary: an item only enters a GSI if it carries both
    key attributes, the two row types are disjoint, and the ``#ASSET#`` /
    ``#PARENT#`` segment namespaces the partitions so the queries cannot collide.
    Everything else (list/filter/search) is served by the OpenSearch projection.

Sharing (people access) lives in the ``shared_with_users`` /
``shared_with_teams`` **maps on the core row** — they are the authz source of
truth, not separate items.

Business-attribute keys on items are snake_case. Structural keys (``PK``,
``SK``, ``GSI4PK``, ``GSI4SK``) stay UPPERCASE. AWS SDK parameter names remain
PascalCase.
"""

from __future__ import annotations

import base64
import json
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError
from domain.errors import (
    CollectionIdConflictError,
    CollectionNotFoundError,
    VersionConflictError,
)
from domain.models import (
    SOFT_DELETE_RETENTION_DAYS,
    Collection,
    CollectionFavorite,
    CollectionItem,
    CollectionRule,
    CollectionStatus,
    CollectionType,
    RuleExclusion,
    get_current_timestamp,
)

logger = Logger(child=True)

# Module-level singleton — reused across warm invocations.
_dynamodb = boto3.resource("dynamodb")

# --- key prefixes / constants ---------------------------------------------

_TENANT_PREFIX = "TENANT#"
_COLLECTION_PREFIX = "COLLECTION#"
_COLLECTION_TYPE_PREFIX = "COLLECTION_TYPE#"
_USER_PREFIX = "USER#"
_ITEM_PREFIX = "ITEM#"
#: GSI4 sort-key separator between the collection and the item key.
_ITEM_SEP = "#ITEM#"
_RULE_PREFIX = "RULE#"
_EXCLUSION_PREFIX = "EXCLUSION#"
_FAVORITE_PREFIX = "FAVORITE#COLLECTION#"

#: Single-item lease guarding concurrent rule evaluation of one collection.
_EVALUATION_LEASE_SK = "LEASE#RULE_EVALUATION"

#: Lease lifetime. Long enough for a normal evaluation, short enough that a
#: crashed run does not block the next attempt for long.
EVALUATION_LEASE_TTL_SECONDS = 300

#: The core-row sort key. MUST stay in sync with the custom authorizer.
CORE_SK = "META#CORE"

#: The table's only GSI, overloaded to serve two disjoint lookups. A second index
#: is unnecessary: an item only enters a GSI if it carries both key attributes,
#: ``ITEM#`` membership rows and ``META#CORE`` rows are disjoint, and the
#: partition values are namespaced by the ``#ASSET#`` / ``#PARENT#`` segment, so
#: the two queries cannot collide.
GSI_LOOKUP_NAME = "GSI4"

#: Sentinel parent so root-level collections form a queryable sibling group
#: ("is this name taken at the top level?" is one query, not a scan).
ROOT_PARENT = "ROOT"

#: Items examined per filtered-scan page. Independent of how many matches a caller
#: wants, because DynamoDB's Limit bounds items EXAMINED, not returned.
_SCAN_PAGE_SIZE = 200


def _parent_lookup_keys(
    tenant_id: str, parent_collection_id: str | None, collection_id: str
) -> tuple[str, str]:
    """Overloaded-index keys for **parent → children** (on ``META#CORE`` rows)."""
    parent = parent_collection_id or ROOT_PARENT
    return (
        f"{_tenant_pk(tenant_id)}#PARENT#{parent}",
        f"{_COLLECTION_PREFIX}{collection_id}",
    )


def _tenant_pk(tenant_id: str) -> str:
    return f"{_TENANT_PREFIX}{tenant_id}"


def _collection_pk(tenant_id: str, collection_id: str) -> str:
    return f"{_tenant_pk(tenant_id)}#{_COLLECTION_PREFIX}{collection_id}"


def _collection_type_pk(tenant_id: str, type_id: str) -> str:
    return f"{_tenant_pk(tenant_id)}#{_COLLECTION_TYPE_PREFIX}{type_id}"


def _user_pk(tenant_id: str, user_id: str) -> str:
    return f"{_tenant_pk(tenant_id)}#{_USER_PREFIX}{user_id}"


def _item_lookup_keys(
    tenant_id: str, asset_id: str, collection_id: str, ref_key: str
) -> tuple[str, str]:
    """Overloaded-index keys for **owning asset → items** (on ``ITEM#`` rows).

    The sort key names BOTH the collection and the item, so the reverse lookup for one
    asset yields every ``(collection, item key)`` pair it owns — several per collection
    once segments are items.
    """
    return (
        f"{_tenant_pk(tenant_id)}#ASSET#{asset_id}",
        f"{_COLLECTION_PREFIX}{collection_id}{_ITEM_SEP}{ref_key}",
    )


def _split_item_lookup_sk(sk: str) -> tuple[str, str] | None:
    """``COLLECTION#{c}#ITEM#{ref_key}`` → ``(c, ref_key)``; ``None`` for anything else."""
    if not sk.startswith(_COLLECTION_PREFIX):
        return None
    rest = sk[len(_COLLECTION_PREFIX) :]
    if _ITEM_SEP not in rest:
        return None
    collection_id, _, ref_key = rest.partition(_ITEM_SEP)
    return (collection_id, ref_key) if collection_id and ref_key else None


def _encode_cursor(last_key: dict[str, Any] | None) -> str | None:
    """Opaque pagination cursor from a DynamoDB ``LastEvaluatedKey``."""
    if not last_key:
        return None
    return base64.urlsafe_b64encode(json.dumps(last_key).encode()).decode()


def _decode_cursor(cursor: str | None) -> dict[str, Any] | None:
    if not cursor:
        return None
    try:
        return json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
    except (ValueError, TypeError):
        logger.warning("Ignoring malformed pagination cursor")
        return None


_STRUCTURAL_KEYS = frozenset({"PK", "SK", "GSI4PK", "GSI4SK", "ttl"})


def _strip_keys(item: dict[str, Any]) -> dict[str, Any]:
    """Drop structural keys so the item can hydrate an ``InternalModel``."""
    return {k: v for k, v in item.items() if k not in _STRUCTURAL_KEYS}


def _numbers_to_int(value: Any) -> Any:
    """DynamoDB returns ``Decimal``; models want ints/floats."""
    if isinstance(value, Decimal):
        return int(value) if value % 1 == 0 else float(value)
    if isinstance(value, dict):
        return {k: _numbers_to_int(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_numbers_to_int(v) for v in value]
    return value


class CollectionsRepository:
    """DynamoDB repository for collections, scoped to one tenant."""

    def __init__(self, table_name: str, tenant_id: str) -> None:
        self._table = _dynamodb.Table(table_name)
        self._tenant_id = tenant_id

    @property
    def tenant_id(self) -> str:
        """The single tenant this repository is scoped to."""
        return self._tenant_id

    # -- core row ----------------------------------------------------------

    def create_collection(self, collection: Collection) -> Collection:
        """Insert a collection core row. Fails if the id already exists."""
        item = collection.model_dump(mode="json", exclude_none=True)
        item["PK"] = _collection_pk(self._tenant_id, collection.collection_id)
        item["SK"] = CORE_SK
        lookup_pk, lookup_sk = _parent_lookup_keys(
            self._tenant_id, collection.parent_collection_id, collection.collection_id
        )
        item["GSI4PK"] = lookup_pk
        item["GSI4SK"] = lookup_sk
        try:
            self._table.put_item(Item=item, ConditionExpression="attribute_not_exists(PK)")
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                # This condition is on the generated collection **id**, not the
                # name, so NAME_CONFLICT would wrongly tell the client to rename.
                raise CollectionIdConflictError() from exc
            raise
        return collection

    def get_collection(self, collection_id: str, *, include_deleted: bool = False) -> Collection:
        """Fetch a collection core row, or raise ``COLLECTION_NOT_FOUND``."""
        response = self._table.get_item(
            Key={
                "PK": _collection_pk(self._tenant_id, collection_id),
                "SK": CORE_SK,
            }
        )
        item = response.get("Item")
        if not item:
            raise CollectionNotFoundError()
        collection = Collection.model_validate(_numbers_to_int(_strip_keys(item)))
        if collection.status == CollectionStatus.DELETED.value and not include_deleted:
            raise CollectionNotFoundError()
        return collection

    def find_collection(self, collection_id: str) -> Collection | None:
        """Like :meth:`get_collection` but returns ``None`` when missing."""
        try:
            return self.get_collection(collection_id)
        except CollectionNotFoundError:
            return None

    def update_collection(
        self,
        collection_id: str,
        updates: dict[str, Any],
        *,
        expected_version: int | None = None,
    ) -> Collection:
        """Apply a partial update with optional optimistic locking.

        ``version`` is always incremented and ``updated_at`` refreshed.
        """
        if not updates:
            return self.get_collection(collection_id)

        # A parent change must move its overloaded-index entry too, or the parent→children
        # index would keep reporting the old parent and sibling name-uniqueness
        # would check the wrong group.
        if "parent_collection_id" in updates:
            lookup_pk, lookup_sk = _parent_lookup_keys(
                self._tenant_id, updates["parent_collection_id"], collection_id
            )
            updates = {**updates, "GSI4PK": lookup_pk, "GSI4SK": lookup_sk}

        set_parts: list[str] = []
        remove_parts: list[str] = []
        names: dict[str, str] = {}
        values: dict[str, Any] = {}

        for idx, (attr, value) in enumerate(updates.items()):
            placeholder = f"#a{idx}"
            names[placeholder] = attr
            if value is None:
                remove_parts.append(placeholder)
            else:
                set_parts.append(f"{placeholder} = :v{idx}")
                values[f":v{idx}"] = value

        set_parts.append("#ver = if_not_exists(#ver, :zero) + :one")
        names["#ver"] = "version"
        values[":one"] = 1
        values[":zero"] = 0

        expression = ""
        if set_parts:
            expression += "SET " + ", ".join(set_parts)
        if remove_parts:
            expression += " REMOVE " + ", ".join(remove_parts)

        condition = "attribute_exists(PK)"
        if expected_version is not None:
            condition += " AND #ver = :expected"
            values[":expected"] = expected_version

        try:
            response = self._table.update_item(
                Key={
                    "PK": _collection_pk(self._tenant_id, collection_id),
                    "SK": CORE_SK,
                },
                UpdateExpression=expression,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
                ConditionExpression=condition,
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                # The condition covers two distinct causes. Re-read to tell them
                # apart: reporting a live-but-stale collection as NOT_FOUND would
                # send the caller looking for a deletion that never happened.
                if expected_version is not None and self.find_collection(collection_id):
                    raise VersionConflictError() from exc
                raise CollectionNotFoundError() from exc
            raise
        return Collection.model_validate(_numbers_to_int(_strip_keys(response["Attributes"])))

    def soft_delete_collection(self, collection_id: str, deleted_by: str) -> Collection:
        """Mark a collection deleted with a purge date (recoverable window)."""
        now = get_current_timestamp()
        purge_at = (
            (datetime.now(UTC) + timedelta(days=SOFT_DELETE_RETENTION_DAYS))
            .isoformat()
            .replace("+00:00", "Z")
        )
        return self.update_collection(
            collection_id,
            {
                "status": CollectionStatus.DELETED.value,
                "deleted_at": now,
                "deleted_by": deleted_by,
                "scheduled_purge_at": purge_at,
                "updated_at": now,
                "updated_by": deleted_by,
            },
        )

    def recover_collection(self, collection_id: str, recovered_by: str) -> Collection:
        """Restore a soft-deleted collection (clears deletion metadata)."""
        now = get_current_timestamp()
        return self.update_collection(
            collection_id,
            {
                "status": CollectionStatus.ACTIVE.value,
                "deleted_at": None,
                "deleted_by": None,
                "scheduled_purge_at": None,
                "updated_at": now,
                "updated_by": recovered_by,
            },
        )

    def hard_delete_collection(self, collection_id: str) -> int:
        """Permanently delete a collection and every child item under its PK."""
        pk = _collection_pk(self._tenant_id, collection_id)
        deleted = 0
        last_key: dict[str, Any] | None = None
        while True:
            kwargs: dict[str, Any] = {
                "KeyConditionExpression": Key("PK").eq(pk),
                "ProjectionExpression": "PK, SK",
            }
            if last_key:
                kwargs["ExclusiveStartKey"] = last_key
            page = self._table.query(**kwargs)
            with self._table.batch_writer() as batch:
                for item in page.get("Items", []):
                    batch.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})
                    deleted += 1
            last_key = page.get("LastEvaluatedKey")
            if not last_key:
                break
        return deleted

    def name_exists_in_parent(
        self, name: str, parent_collection_id: str | None, *, exclude_id: str | None = None
    ) -> bool:
        """Sibling name-uniqueness check.

        Reads the siblings from ``list_children`` (the parent → children GSI; root
        collections share the ``PARENT#ROOT`` sentinel group).
        """
        siblings = self.list_children(parent_collection_id)
        target = name.strip().casefold()
        return any(
            c.name.strip().casefold() == target and c.collection_id != exclude_id for c in siblings
        )

    def list_children(self, parent_collection_id: str | None) -> list[Collection]:
        """Direct children of a collection (or of the root).

        Queries the overloaded GSI (parent → children partition) rather than scanning: the
        cost now grows with one parent's children instead of the whole tenant.
        Used by the correctness-critical paths that cannot rely on the
        eventually-consistent search projection — sibling name-uniqueness and
        cascade delete.

        The index projects only the attributes those paths read, so the returned
        models are partial by design (no metadata, no sharing maps). Callers
        needing the full row re-read it by id.
        """
        lookup_pk, _ = _parent_lookup_keys(self._tenant_id, parent_collection_id, "")
        children: list[Collection] = []
        last_key: dict[str, Any] | None = None
        while True:
            kwargs: dict[str, Any] = {
                "IndexName": GSI_LOOKUP_NAME,
                "KeyConditionExpression": Key("GSI4PK").eq(lookup_pk),
                # Soft-deleted collections are not siblings for naming purposes
                # and must not be cascade-deleted twice.
                "FilterExpression": Attr("status").eq(CollectionStatus.ACTIVE.value),
            }
            if last_key:
                kwargs["ExclusiveStartKey"] = last_key
            page = self._table.query(**kwargs)
            for item in page.get("Items", []):
                data = _numbers_to_int(_strip_keys(item))
                # The projection omits fields the model requires, so fill the
                # identity ones the index does carry.
                data.setdefault("tenant_id", self._tenant_id)
                data.setdefault("parent_collection_id", parent_collection_id)
                children.append(Collection.model_validate(data))
            last_key = page.get("LastEvaluatedKey")
            if not last_key:
                break
        return children

    def _scan_filtered(
        self,
        *,
        filter_expression: Any,
        limit: int,
        start_key: dict[str, Any] | None = None,
        max_pages: int = 20,
    ) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        """Scan with a filter, accumulating up to ``limit`` MATCHING items.

        DynamoDB's ``Limit`` bounds items **examined**, not items returned: with a
        ``FilterExpression`` a page can come back empty while plenty of matches
        remain further along. A single-page scan therefore under-reports, which for
        the purge sweep meant it could purge nothing at all on a large table while
        expired collections sat there indefinitely.

        The tenant predicate is ANDed in **here**, not by callers: tenant scoping is
        a property of this helper rather than something every call site has to
        remember, and it keeps the scoping visible at the ``scan()`` call for the
        repository guardrail.

        Bounded by ``max_pages`` so one call cannot walk an unbounded table; the
        returned key lets the caller resume.
        """
        collected: list[dict[str, Any]] = []
        last_key = start_key
        pages = 0
        while pages < max_pages and len(collected) < limit:
            pages += 1
            kwargs: dict[str, Any] = {
                # Tenant-scoped unconditionally — never delegated to the caller.
                "FilterExpression": Attr("tenant_id").eq(self._tenant_id) & filter_expression,
                # Examine a full page regardless of how many matches are wanted;
                # the filter decides how many of them come back.
                "Limit": max(limit, _SCAN_PAGE_SIZE),
            }
            if last_key:
                kwargs["ExclusiveStartKey"] = last_key
            page = self._table.scan(**kwargs)
            collected.extend(page.get("Items", []))
            last_key = page.get("LastEvaluatedKey")
            if not last_key:
                # Table exhausted: no more matches exist.
                return collected[:limit], None

        # Trim to the requested page and resume from the key that follows it.
        if len(collected) > limit:
            return collected[:limit], last_key
        return collected, last_key

    def list_collections(
        self, *, limit: int = 50, cursor: str | None = None
    ) -> tuple[list[Collection], str | None]:
        """List the tenant's active collections (DynamoDB fallback path).

        Production listing/filtering is served by OpenSearch; this exists so the
        API is functional before the index worker catches up and for admin
        tooling.

        Fills the page across DynamoDB pages — see :meth:`_scan_filtered` for why
        a single filtered scan can return an empty page while matches remain.
        """
        prefix = f"{_tenant_pk(self._tenant_id)}#{_COLLECTION_PREFIX}"
        items, last_key = self._scan_filtered(
            # _scan_filtered ANDs in the tenant predicate.
            filter_expression=Attr("SK").eq(CORE_SK)
            & Attr("PK").begins_with(prefix)
            & Attr("status").eq(CollectionStatus.ACTIVE.value),
            limit=max(limit, 1),
            start_key=_decode_cursor(cursor),
        )
        return [
            Collection.model_validate(_numbers_to_int(_strip_keys(i))) for i in items
        ], _encode_cursor(last_key)

    def list_with_cover_art(
        self, *, limit: int = 100, cursor: str | None = None
    ) -> tuple[list[Collection], str | None]:
        """Active collections that carry presentation art — the credits surface.

        Deliberately reads the SAME core rows that render the cards, rather than a
        separate art index that a write could leave behind. A credits list exists
        to discharge a licence obligation, so it must not be able to disagree with
        what is actually on screen; an index row would buy a cheaper read and pay
        for it with a drift mode that is invisible until someone audits.

        ``cover_art`` is a map that is present-but-empty on every collection
        (``Field(default_factory=dict)`` survives ``exclude_none``), so the filter
        tests its SIZE. ``attribute_exists`` would match the whole tenant.

        Cost, stated honestly: a filtered scan's ``FilterExpression`` trims what
        comes BACK, not what is read, so this pays to examine the table's other
        row types (asset membership dominates on a large collection) even though it
        returns only core rows. That is why it is bounded by ``_scan_filtered`` and
        paginated: an audit page may take several calls to walk a big tenant, which
        is the right trade for a surface read by an operator rather than a card.
        """
        prefix = f"{_tenant_pk(self._tenant_id)}#{_COLLECTION_PREFIX}"
        items, last_key = self._scan_filtered(
            # _scan_filtered ANDs in the tenant predicate.
            filter_expression=Attr("SK").eq(CORE_SK)
            & Attr("PK").begins_with(prefix)
            & Attr("status").eq(CollectionStatus.ACTIVE.value)
            & Attr("cover_art").size().gt(0),
            limit=max(limit, 1),
            start_key=_decode_cursor(cursor),
        )
        return [
            Collection.model_validate(_numbers_to_int(_strip_keys(i))) for i in items
        ], _encode_cursor(last_key)

    def list_expired_soft_deleted(self, *, limit: int = 100) -> list[Collection]:
        """Soft-deleted collections whose purge date has passed.

        Paginates: a single filtered scan could examine ``limit`` items, match
        none of them, and report nothing to purge while expired collections
        remained — the sweep would then never make progress.
        """
        now = get_current_timestamp()
        prefix = f"{_tenant_pk(self._tenant_id)}#{_COLLECTION_PREFIX}"
        items, _ = self._scan_filtered(
            # Tenant-scoped by _scan_filtered: the purge sweep runs per tenant,
            # never across them.
            filter_expression=Attr("SK").eq(CORE_SK)
            & Attr("PK").begins_with(prefix)
            & Attr("status").eq(CollectionStatus.DELETED.value)
            & Attr("scheduled_purge_at").lt(now),
            limit=limit,
        )
        return [Collection.model_validate(_numbers_to_int(_strip_keys(i))) for i in items]

    def adjust_counts(
        self, collection_id: str, *, asset_delta: int = 0, sub_collection_delta: int = 0
    ) -> None:
        """Atomically adjust the cached counters.

        These are an optimistic cache — OpenSearch is the display authority —
        so a failure here is logged, not raised.
        """
        if not asset_delta and not sub_collection_delta:
            return
        set_parts: list[str] = []
        names: dict[str, str] = {}
        values: dict[str, Any] = {":zero": 0}
        if asset_delta:
            set_parts.append("#ac = if_not_exists(#ac, :zero) + :ad")
            names["#ac"] = "asset_count"
            values[":ad"] = asset_delta
        if sub_collection_delta:
            set_parts.append("#sc = if_not_exists(#sc, :zero) + :sd")
            names["#sc"] = "sub_collection_count"
            values[":sd"] = sub_collection_delta
        try:
            self._table.update_item(
                Key={
                    "PK": _collection_pk(self._tenant_id, collection_id),
                    "SK": CORE_SK,
                },
                UpdateExpression="SET " + ", ".join(set_parts),
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
                ConditionExpression="attribute_exists(PK)",
            )
        except ClientError:
            logger.warning(
                "Count adjustment failed (cache only)",
                extra={"collection_id": collection_id},
            )

    # -- item membership --------------------------------

    def add_item(self, item: CollectionItem) -> bool:
        """Add an item. Returns False when its key is already present (no-op)."""
        if not item.asset_id:
            raise ValueError("a collection item must name an owning asset")
        # DynamoDB has no float type; a region item's box is fractional.
        row = json.loads(item.model_dump_json(exclude_none=True), parse_float=Decimal)
        row["PK"] = _collection_pk(self._tenant_id, item.collection_id)
        row["SK"] = f"{_ITEM_PREFIX}{item.ref_key}"
        lookup_pk, lookup_sk = _item_lookup_keys(
            self._tenant_id, item.asset_id, item.collection_id, item.ref_key
        )
        row["GSI4PK"] = lookup_pk
        row["GSI4SK"] = lookup_sk
        try:
            self._table.put_item(Item=row, ConditionExpression="attribute_not_exists(SK)")
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def put_item_replacing(self, item: CollectionItem, replaced_key: str) -> bool:
        """Replace ``replaced_key`` with ``item`` at the same position, atomically.

        "Changing an item's in/out replaces the item at the same position" (owner
        decision). Returns False when the old row was gone or the new key already
        existed — either way nothing moved.
        """
        if not item.asset_id:
            raise ValueError("a collection item must name an owning asset")
        # DynamoDB has no float type; a region item's box is fractional.
        row = json.loads(item.model_dump_json(exclude_none=True), parse_float=Decimal)
        pk = _collection_pk(self._tenant_id, item.collection_id)
        row["PK"] = pk
        row["SK"] = f"{_ITEM_PREFIX}{item.ref_key}"
        lookup_pk, lookup_sk = _item_lookup_keys(
            self._tenant_id, item.asset_id, item.collection_id, item.ref_key
        )
        row["GSI4PK"] = lookup_pk
        row["GSI4SK"] = lookup_sk
        try:
            self._table.meta.client.transact_write_items(
                TransactItems=[
                    {
                        "Delete": {
                            "TableName": self._table.name,
                            "Key": {"PK": pk, "SK": f"{_ITEM_PREFIX}{replaced_key}"},
                            "ConditionExpression": "attribute_exists(SK)",
                        }
                    },
                    {
                        "Put": {
                            "TableName": self._table.name,
                            "Item": row,
                            "ConditionExpression": "attribute_not_exists(SK)",
                        }
                    },
                ]
            )
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] in (
                "TransactionCanceledException",
                "ConditionalCheckFailedException",
            ):
                return False
            raise

    def remove_item(self, collection_id: str, ref_key: str) -> bool:
        """Remove one item by key. Returns False when it was not present."""
        try:
            self._table.delete_item(
                Key={
                    "PK": _collection_pk(self._tenant_id, collection_id),
                    "SK": f"{_ITEM_PREFIX}{ref_key}",
                },
                ConditionExpression="attribute_exists(SK)",
            )
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def get_item(self, collection_id: str, ref_key: str) -> CollectionItem | None:
        """Fetch a single item row."""
        response = self._table.get_item(
            Key={
                "PK": _collection_pk(self._tenant_id, collection_id),
                "SK": f"{_ITEM_PREFIX}{ref_key}",
            }
        )
        row = response.get("Item")
        if not row:
            return None
        return CollectionItem.model_validate(_numbers_to_int(_strip_keys(row)))

    def list_items(
        self, collection_id: str, *, limit: int = 50, cursor: str | None = None
    ) -> tuple[list[CollectionItem], str | None]:
        """Page through a collection's items in key order.

        DynamoDB returns the partition in ``SK`` order, which is ref-key order, not
        ``position`` order; callers that need the collection's play order sort the
        page by ``(position, ref_key)`` — ``list_all_items`` does, for the whole set.
        """
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(_collection_pk(self._tenant_id, collection_id))
            & Key("SK").begins_with(_ITEM_PREFIX),
            "Limit": max(limit, 1),
        }
        start_key = _decode_cursor(cursor)
        if start_key:
            kwargs["ExclusiveStartKey"] = start_key
        page = self._table.query(**kwargs)
        items = [
            CollectionItem.model_validate(_numbers_to_int(_strip_keys(i)))
            for i in page.get("Items", [])
        ]
        return items, _encode_cursor(page.get("LastEvaluatedKey"))

    def list_all_items(self, collection_id: str) -> list[CollectionItem]:
        """Every item in a collection, in play order ``(position, ref_key)``."""
        items: list[CollectionItem] = []
        last_key: dict[str, Any] | None = None
        while True:
            kwargs: dict[str, Any] = {
                "KeyConditionExpression": Key("PK").eq(
                    _collection_pk(self._tenant_id, collection_id)
                )
                & Key("SK").begins_with(_ITEM_PREFIX),
            }
            if last_key:
                kwargs["ExclusiveStartKey"] = last_key
            page = self._table.query(**kwargs)
            items.extend(
                CollectionItem.model_validate(_numbers_to_int(_strip_keys(i)))
                for i in page.get("Items", [])
            )
            last_key = page.get("LastEvaluatedKey")
            if not last_key:
                break
        items.sort(key=lambda i: (i.position, i.ref_key))
        return items

    def max_position(self, collection_id: str) -> int:
        """The largest ``position`` in the collection (0 when empty)."""
        best = 0
        last_key: dict[str, Any] | None = None
        while True:
            kwargs: dict[str, Any] = {
                "KeyConditionExpression": Key("PK").eq(
                    _collection_pk(self._tenant_id, collection_id)
                )
                & Key("SK").begins_with(_ITEM_PREFIX),
                "ProjectionExpression": "#pos",
                "ExpressionAttributeNames": {"#pos": "position"},
            }
            if last_key:
                kwargs["ExclusiveStartKey"] = last_key
            page = self._table.query(**kwargs)
            for row in page.get("Items", []):
                best = max(best, int(row.get("position") or 0))
            last_key = page.get("LastEvaluatedKey")
            if not last_key:
                break
        return best

    def set_position(self, collection_id: str, ref_key: str, position: int) -> bool:
        """Move one item to ``position``. Returns False when the item is gone."""
        try:
            self._table.update_item(
                Key={
                    "PK": _collection_pk(self._tenant_id, collection_id),
                    "SK": f"{_ITEM_PREFIX}{ref_key}",
                },
                UpdateExpression="SET #pos = :pos",
                ConditionExpression="attribute_exists(SK)",
                ExpressionAttributeNames={"#pos": "position"},
                ExpressionAttributeValues={":pos": int(position)},
            )
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def list_all_item_keys(self, collection_id: str) -> set[str]:
        """Every item key in a collection (used by rule reconciliation)."""
        keys: set[str] = set()
        last_key: dict[str, Any] | None = None
        while True:
            kwargs: dict[str, Any] = {
                "KeyConditionExpression": Key("PK").eq(
                    _collection_pk(self._tenant_id, collection_id)
                )
                & Key("SK").begins_with(_ITEM_PREFIX),
                "ProjectionExpression": "ref_key",
            }
            if last_key:
                kwargs["ExclusiveStartKey"] = last_key
            page = self._table.query(**kwargs)
            for row in page.get("Items", []):
                keys.add(row["ref_key"])
            last_key = page.get("LastEvaluatedKey")
            if not last_key:
                break
        return keys

    def list_rule_added_item_keys(self, collection_id: str) -> set[str]:
        """Item keys that were added by a rule (safe for the evaluator to remove).

        Manually-added items are never removed by rule reconciliation — that is
        what makes a *hybrid* collection's manual base set stable.
        """
        keys: set[str] = set()
        last_key: dict[str, Any] | None = None
        while True:
            kwargs: dict[str, Any] = {
                "KeyConditionExpression": Key("PK").eq(
                    _collection_pk(self._tenant_id, collection_id)
                )
                & Key("SK").begins_with(_ITEM_PREFIX),
                "FilterExpression": "added_via = :rule",
                "ExpressionAttributeValues": {":rule": "rule"},
                "ProjectionExpression": "ref_key",
            }
            if last_key:
                kwargs["ExclusiveStartKey"] = last_key
            page = self._table.query(**kwargs)
            for row in page.get("Items", []):
                keys.add(row["ref_key"])
            last_key = page.get("LastEvaluatedKey")
            if not last_key:
                break
        return keys

    def find_items_for_asset(self, asset_id: str) -> list[tuple[str, str]]:
        """Overloaded-index reverse lookup — every ``(collection_id, ref_key)`` the asset owns.

        Used by the purge-cleanup worker, which is why this index is retained
        while all other listing moved to OpenSearch. Note it is NOT strongly
        consistent — DynamoDB GSIs cannot be read with ConsistentRead; the
        worker's retries and DLQ cover the propagation window.
        """
        pairs: list[tuple[str, str]] = []
        # Built by the shared helper so the two writers of this partition cannot
        # drift from the reader.
        gsi4pk, _ = _item_lookup_keys(self._tenant_id, asset_id, "", "")
        last_key: dict[str, Any] | None = None
        while True:
            kwargs: dict[str, Any] = {
                "IndexName": GSI_LOOKUP_NAME,
                "KeyConditionExpression": Key("GSI4PK").eq(gsi4pk),
            }
            if last_key:
                kwargs["ExclusiveStartKey"] = last_key
            page = self._table.query(**kwargs)
            for row in page.get("Items", []):
                split = _split_item_lookup_sk(row.get("GSI4SK", ""))
                if split is not None:
                    pairs.append(split)
            last_key = page.get("LastEvaluatedKey")
            if not last_key:
                break
        return pairs

    def find_collections_for_asset(self, asset_id: str) -> list[str]:
        """Distinct collections holding any item of ``asset_id``, in first-seen order."""
        seen: dict[str, None] = {}
        for collection_id, _ in self.find_items_for_asset(asset_id):
            seen.setdefault(collection_id, None)
        return list(seen)

    # -- rule exclusions ---------------------------------------------------

    def add_exclusion(self, exclusion: RuleExclusion) -> None:
        """Tombstone a rule-added item so the evaluator never re-adds it."""
        item = exclusion.model_dump(mode="json", exclude_none=True)
        item["PK"] = _collection_pk(self._tenant_id, exclusion.collection_id)
        item["SK"] = f"{_EXCLUSION_PREFIX}{exclusion.ref_key}"
        self._table.put_item(Item=item)

    def remove_exclusion(self, collection_id: str, ref_key: str) -> None:
        """Allow a previously-excluded item to be re-added by rules."""
        self._table.delete_item(
            Key={
                "PK": _collection_pk(self._tenant_id, collection_id),
                "SK": f"{_EXCLUSION_PREFIX}{ref_key}",
            }
        )

    def list_exclusions(self, collection_id: str) -> set[str]:
        """Item keys excluded from rule re-add for this collection."""
        excluded: set[str] = set()
        last_key: dict[str, Any] | None = None
        while True:
            kwargs: dict[str, Any] = {
                "KeyConditionExpression": Key("PK").eq(
                    _collection_pk(self._tenant_id, collection_id)
                )
                & Key("SK").begins_with(_EXCLUSION_PREFIX),
                "ProjectionExpression": "ref_key",
            }
            if last_key:
                kwargs["ExclusiveStartKey"] = last_key
            page = self._table.query(**kwargs)
            for item in page.get("Items", []):
                excluded.add(item["ref_key"])
            last_key = page.get("LastEvaluatedKey")
            if not last_key:
                break
        return excluded

    # -- rules -------------------------------------------------------------

    def put_rule(self, rule: CollectionRule) -> CollectionRule:
        """Create or replace a rule."""
        item = rule.model_dump(mode="json", exclude_none=True)
        item["PK"] = _collection_pk(self._tenant_id, rule.collection_id)
        item["SK"] = f"{_RULE_PREFIX}{rule.rule_id}"
        self._table.put_item(Item=item)
        return rule

    def get_rule(self, collection_id: str, rule_id: str) -> CollectionRule | None:
        """Fetch one rule."""
        response = self._table.get_item(
            Key={
                "PK": _collection_pk(self._tenant_id, collection_id),
                "SK": f"{_RULE_PREFIX}{rule_id}",
            }
        )
        item = response.get("Item")
        if not item:
            return None
        return CollectionRule.model_validate(_numbers_to_int(_strip_keys(item)))

    def list_rules(self, collection_id: str) -> list[CollectionRule]:
        """All rules attached to a collection."""
        page = self._table.query(
            KeyConditionExpression=Key("PK").eq(_collection_pk(self._tenant_id, collection_id))
            & Key("SK").begins_with(_RULE_PREFIX)
        )
        return [
            CollectionRule.model_validate(_numbers_to_int(_strip_keys(i)))
            for i in page.get("Items", [])
        ]

    def delete_rule(self, collection_id: str, rule_id: str) -> bool:
        """Delete a rule. Returns False when it did not exist."""
        try:
            self._table.delete_item(
                Key={
                    "PK": _collection_pk(self._tenant_id, collection_id),
                    "SK": f"{_RULE_PREFIX}{rule_id}",
                },
                ConditionExpression="attribute_exists(SK)",
            )
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    # -- evaluation lease --------------------------------------------------

    def acquire_evaluation_lease(
        self, collection_id: str, holder: str, *, ttl_seconds: int = EVALUATION_LEASE_TTL_SECONDS
    ) -> bool:
        """Take a short-lived evaluation lease. False when one is already held.

        This is what makes a manual "Evaluate Now" safe against a double-click:
        the conditional write succeeds for exactly one caller. The lease carries
        an expiry so a crashed evaluation self-heals instead of wedging the
        collection — the condition accepts an *expired* lease as free.
        """
        now = int(time.time())
        expires_at = now + ttl_seconds
        try:
            self._table.put_item(
                Item={
                    "PK": _collection_pk(self._tenant_id, collection_id),
                    "SK": _EVALUATION_LEASE_SK,
                    "tenant_id": self._tenant_id,
                    "collection_id": collection_id,
                    "holder": holder,
                    "acquired_at": get_current_timestamp(),
                    "expires_at_epoch": expires_at,
                    # TTL attribute so DynamoDB reaps abandoned leases.
                    "ttl": expires_at,
                },
                ConditionExpression="attribute_not_exists(SK) OR expires_at_epoch < :now",
                ExpressionAttributeValues={":now": now},
            )
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def release_evaluation_lease(self, collection_id: str) -> None:
        """Release the evaluation lease (best-effort)."""
        try:
            self._table.delete_item(
                Key={
                    "PK": _collection_pk(self._tenant_id, collection_id),
                    "SK": _EVALUATION_LEASE_SK,
                }
            )
        except ClientError:
            logger.warning(
                "Failed to release evaluation lease; it will expire",
                extra={"collection_id": collection_id},
            )

    # -- favorites ---------------------------------------------------------

    def add_favorite(self, favorite: CollectionFavorite) -> None:
        """Mark a collection as a favorite for one user."""
        item = favorite.model_dump(mode="json", exclude_none=True)
        item["PK"] = _user_pk(self._tenant_id, favorite.user_id)
        item["SK"] = f"{_FAVORITE_PREFIX}{favorite.collection_id}"
        self._table.put_item(Item=item)

    def remove_favorite(self, user_id: str, collection_id: str) -> None:
        """Un-favorite a collection for one user."""
        self._table.delete_item(
            Key={
                "PK": _user_pk(self._tenant_id, user_id),
                "SK": f"{_FAVORITE_PREFIX}{collection_id}",
            }
        )

    def is_favorite(self, user_id: str, collection_id: str) -> bool:
        """Whether a collection is favorited by this user."""
        response = self._table.get_item(
            Key={
                "PK": _user_pk(self._tenant_id, user_id),
                "SK": f"{_FAVORITE_PREFIX}{collection_id}",
            }
        )
        return "Item" in response

    def list_favorites(self, user_id: str) -> list[CollectionFavorite]:
        """A user's favorites, most recent first.

        Pages to exhaustion: a single ``query`` stops at DynamoDB's 1 MB limit,
        which would silently truncate a heavy user's favorites list.
        """
        favorites: list[CollectionFavorite] = []
        last_key: dict[str, Any] | None = None
        while True:
            kwargs: dict[str, Any] = {
                "KeyConditionExpression": Key("PK").eq(_user_pk(self._tenant_id, user_id))
                & Key("SK").begins_with(_FAVORITE_PREFIX),
            }
            if last_key:
                kwargs["ExclusiveStartKey"] = last_key
            page = self._table.query(**kwargs)
            favorites.extend(
                CollectionFavorite.model_validate(_numbers_to_int(_strip_keys(i)))
                for i in page.get("Items", [])
            )
            last_key = page.get("LastEvaluatedKey")
            if not last_key:
                break
        favorites.sort(key=lambda f: f.favorited_at, reverse=True)
        return favorites

    # -- collection types --------------------------------------------------

    def put_collection_type(self, collection_type: CollectionType) -> CollectionType:
        """Create or replace a collection type."""
        item = collection_type.model_dump(mode="json", exclude_none=True)
        item["PK"] = _collection_type_pk(self._tenant_id, collection_type.type_id)
        item["SK"] = CORE_SK
        self._table.put_item(Item=item)
        return collection_type

    def create_collection_type_if_absent(self, collection_type: CollectionType) -> bool:
        """Seed a type only when it does not already exist."""
        item = collection_type.model_dump(mode="json", exclude_none=True)
        item["PK"] = _collection_type_pk(self._tenant_id, collection_type.type_id)
        item["SK"] = CORE_SK
        try:
            self._table.put_item(Item=item, ConditionExpression="attribute_not_exists(PK)")
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def get_collection_type(self, type_id: str) -> CollectionType | None:
        """Fetch one collection type."""
        response = self._table.get_item(
            Key={"PK": _collection_type_pk(self._tenant_id, type_id), "SK": CORE_SK}
        )
        item = response.get("Item")
        if not item:
            return None
        return CollectionType.model_validate(_numbers_to_int(_strip_keys(item)))

    def list_collection_types(self) -> list[CollectionType]:
        """Every collection type in the tenant."""
        prefix = f"{_tenant_pk(self._tenant_id)}#{_COLLECTION_TYPE_PREFIX}"
        types: list[CollectionType] = []
        last_key: dict[str, Any] | None = None
        while True:
            kwargs: dict[str, Any] = {
                # Tenant-scoped by an explicit tenant_id predicate.
                "FilterExpression": Attr("SK").eq(CORE_SK)
                & Attr("PK").begins_with(prefix)
                & Attr("tenant_id").eq(self._tenant_id),
            }
            if last_key:
                kwargs["ExclusiveStartKey"] = last_key
            page = self._table.scan(**kwargs)
            types.extend(
                CollectionType.model_validate(_numbers_to_int(_strip_keys(i)))
                for i in page.get("Items", [])
            )
            last_key = page.get("LastEvaluatedKey")
            if not last_key:
                break
        types.sort(key=lambda t: t.name)
        return types

    def delete_collection_type(self, type_id: str) -> bool:
        """Delete a collection type. Returns False when it did not exist."""
        try:
            self._table.delete_item(
                Key={
                    "PK": _collection_type_pk(self._tenant_id, type_id),
                    "SK": CORE_SK,
                },
                ConditionExpression="attribute_exists(PK)",
            )
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise
