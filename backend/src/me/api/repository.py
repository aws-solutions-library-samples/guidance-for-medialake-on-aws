"""Data access for the Me (preferences) service, in its own table (``ME_TABLE_NAME``).

Keys:
    PK=USER#{u}              SK=SETTINGS        settings that follow the person
                                                (appearance, localization)
    PK=TENANT#{t}#USER#{u}   SK=SETTINGS        per-tenant settings (onboarding)
                             SK=FAV#..., FAVKEY#..., RECENT#ASSET#..., SEARCHHIST#...,
                             SAVEDSEARCH#...    per-tenant favorites, recents, searches

The Me Lambda has access to this table only. Identity, account and membership rows
are the Users domain's (users table).

All DynamoDB business-attribute keys are snake_case per the snake_case
backend refactor. Structural keys (PK, SK, GSI{N}PK, GSI{N}SK) remain
UPPERCASE. AWS SDK parameter names (KeyConditionExpression,
ExpressionAttributeValues, etc.) remain in the AWS-defined form.
"""

import base64
import binascii
import json
import math
import time
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

from models import (
    PERSONAL_NAMESPACES,
    SETTINGS_DEFAULTS,
    SPACE_PREF_MAX_BYTES,
    SPACE_PREF_MAX_ITEMS,
    FavoriteMetadata,
    FavoriteResponse,
    RecentAssetResponse,
    SavedSearchResponse,
    SearchHistoryEntryResponse,
    _deep_merge,
    get_settings_with_defaults,
)
from shared_utilities.exceptions import (
    ConflictError,
    PayloadTooLargeError,
    ValidationError,
)
from shared_utilities.tenant_keys import user_pk

logger = Logger(child=True)


# Domain-specific DynamoDB keys to strip from raw items before hydration.
# ``entity_type`` is a discriminator column (snake_case per refactor);
# structural keys (PK, SK, GSI*PK/SK) are handled by the default set in
# shared_utilities.dynamo_utils.
_ME_EXTRA_KEYS: frozenset[str] = frozenset({"entity_type"})

_SETTINGS_BOOKKEEPING = frozenset({"PK", "SK", "user_id", "entity_type", "updated_at"})


def _to_dynamo(value: Any) -> Any:
    """Make a JSON value storable by the boto3 resource layer.

    JSON numbers with a fraction arrive as ``float``, which the DynamoDB resource
    serializer rejects with a ``TypeError``; nothing mapped that error, so a filter
    such as ``{"ratio": 1.5}`` failed the request with a bare 502. Floats become
    ``Decimal`` (via ``str`` so 0.1 stays 0.1). NaN and infinity have no DynamoDB
    representation and are rejected as a client error.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValidationError("Numbers must be finite")
        return Decimal(str(value))
    if isinstance(value, dict):
        return {k: _to_dynamo(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_to_dynamo(v) for v in value]
    return value


def _is_conditional_failure(exc: ClientError) -> bool:
    return exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def _settings_view(stored: dict[str, Any], namespaces: list[str] | None = None) -> dict[str, Any]:
    """Settings with defaults applied, plus which namespaces the user has actually saved.

    ``savedNamespaces`` lets a client tell "the user chose this" from "this is the
    default". The frontend keeps a local copy of appearance and language for the
    signed-out pages and treats the backend as the source of truth once signed in;
    a namespace the user never saved must not overwrite their local choice, it is
    seeded from it instead.
    """
    values = _strip_settings_bookkeeping(stored)
    view = get_settings_with_defaults(values, namespaces)
    view["savedNamespaces"] = [ns for ns in view if ns in values]
    return view


def _strip_settings_bookkeeping(item: dict[str, Any]) -> dict[str, Any]:
    """A settings item without its key, bookkeeping and per-namespace revisions."""
    return {
        k: v for k, v in item.items() if k not in _SETTINGS_BOOKKEEPING and not k.startswith("rev_")
    }


class MeRepository:
    """Repository for Me Service data access."""

    def __init__(self, table_name: str):
        """``table_name``: the Me table."""
        self._dynamodb = boto3.resource("dynamodb")
        self._table = self._dynamodb.Table(table_name)

    # =========================================================================
    # Settings Operations
    # =========================================================================

    # Settings live in two items: the namespaces that follow the person
    # (PERSONAL_NAMESPACES, PK=USER#{u}) and those that differ per tenant
    # (PK=TENANT#{t}#USER#{u}). Writes are per namespace and optimistic: each
    # namespace is its own attribute with a revision counter (``rev_<namespace>``),
    # and a write SETs only the namespaces it changes, conditioned on the revision
    # it read. Writes to different namespaces never touch each other; concurrent
    # writes to the same namespace both land (the loser re-reads and re-merges).
    _SETTINGS_WRITE_ATTEMPTS = 5

    @staticmethod
    def _settings_key(tenant_id: str, user_id: str, namespace: str) -> dict[str, str]:
        if namespace in PERSONAL_NAMESPACES:
            return {"PK": f"USER#{user_id}", "SK": "SETTINGS"}
        return {"PK": user_pk(tenant_id, user_id), "SK": "SETTINGS"}

    def _settings_groups(
        self, tenant_id: str, user_id: str, namespaces: list[str]
    ) -> list[tuple[dict[str, str], list[str]]]:
        """``namespaces`` grouped by the item they are stored in."""
        groups: dict[str, tuple[dict[str, str], list[str]]] = {}
        for ns in namespaces:
            key = self._settings_key(tenant_id, user_id, ns)
            groups.setdefault(key["PK"], (key, []))[1].append(ns)
        return list(groups.values())

    def get_settings(
        self,
        tenant_id: str,
        user_id: str,
        namespaces: list[str] | None = None,
        *,
        consistent: bool = False,
    ) -> dict[str, Any]:
        """Settings with defaults applied, plus ``savedNamespaces``.

        A read failure propagates: answering defaults made an outage look like a
        user who had never changed anything, and the client applied them.
        """
        wanted = [ns for ns in SETTINGS_DEFAULTS if not namespaces or ns in namespaces]
        stored: dict[str, Any] = {}
        for key, group in self._settings_groups(tenant_id, user_id, wanted):
            item = self._table.get_item(Key=key, ConsistentRead=consistent).get("Item") or {}
            stored.update({ns: item[ns] for ns in group if ns in item})
        return _settings_view(stored, namespaces)

    def _read_settings_item(self, key: dict[str, str]) -> dict[str, Any]:
        """One settings item, strongly consistent, or {} when absent."""
        return self._table.get_item(Key=key, ConsistentRead=True).get("Item") or {}

    def _write_namespaces(
        self,
        key: dict[str, str],
        user_id: str,
        compute: Any,
        namespaces: list[str],
    ) -> dict[str, Any]:
        """Conditionally write ``compute(stored)[ns]`` for each namespace of one item.

        Returns the item's stored namespace values after the write. ``compute`` maps
        the stored item to ``{namespace: value | None}``; ``None`` REMOVEs it.
        """
        for attempt in range(1, self._SETTINGS_WRITE_ATTEMPTS + 1):
            stored = self._read_settings_item(key)
            values = compute(stored)
            names: dict[str, str] = {}
            vals: dict[str, Any] = {
                ":now": datetime.now(UTC).isoformat(),
                ":uid": user_id,
                ":et": "USER_SETTINGS",
                ":one": 1,
            }
            sets = ["updated_at = :now", "user_id = :uid", "entity_type = :et"]
            removes: list[str] = []
            conditions: list[str] = []
            for i, ns in enumerate(namespaces):
                names[f"#ns{i}"] = ns
                names[f"#rev{i}"] = f"rev_{ns}"
                rev = stored.get(f"rev_{ns}")
                if rev is None:
                    conditions.append(f"attribute_not_exists(#rev{i})")
                    sets.append(f"#rev{i} = :one")
                else:
                    vals[f":rev{i}"] = rev
                    conditions.append(f"#rev{i} = :rev{i}")
                    sets.append(f"#rev{i} = #rev{i} + :one")
                if values[ns] is None:
                    removes.append(f"#ns{i}")
                else:
                    vals[f":val{i}"] = _to_dynamo(values[ns])
                    sets.append(f"#ns{i} = :val{i}")
            expression = "SET " + ", ".join(sets)
            if removes:
                expression += " REMOVE " + ", ".join(removes)
            try:
                response = self._table.update_item(
                    Key=key,
                    UpdateExpression=expression,
                    ConditionExpression=" AND ".join(conditions),
                    ExpressionAttributeNames=names,
                    ExpressionAttributeValues=vals,
                    ReturnValues="ALL_NEW",
                )
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                    raise
                logger.info(
                    "Settings write raced another write; re-reading",
                    extra={"user_id": user_id, "namespaces": namespaces, "attempt": attempt},
                )
                continue
            return _strip_settings_bookkeeping(response["Attributes"])
        raise ConflictError("Settings are being changed elsewhere; try again")

    def update_settings(
        self, tenant_id: str, user_id: str, updates: dict[str, Any]
    ) -> dict[str, Any]:
        """Deep-merge a partial update into the named namespaces, atomically per namespace.

        Returns the complete settings after the update (defaults applied).
        """
        namespaces = [ns for ns in SETTINGS_DEFAULTS if updates.get(ns) is not None]
        if not namespaces:
            return self.get_settings(tenant_id, user_id)

        for key, group in self._settings_groups(tenant_id, user_id, namespaces):

            def compute(stored: dict[str, Any], group: list[str] = group) -> dict[str, Any]:
                current = get_settings_with_defaults(_strip_settings_bookkeeping(stored), group)
                return {ns: _deep_merge(current[ns], updates[ns]) for ns in group}

            self._write_namespaces(key, user_id, compute, group)
        return self.get_settings(tenant_id, user_id, consistent=True)

    # =========================================================================
    # Favorites Operations
    # =========================================================================

    # Favorites layout (one partition per user per tenant):
    #   SK = FAV#{reverseTs}#{itemType}#{itemId}   the favorite; newest first
    #   SK = FAVKEY#{itemType}#{itemId}            lookup marker -> favorite SK
    # Time leads the favorite key so an unfiltered list is newest first across
    # types (a type-first key grouped every asset before any collection). The
    # marker gives an atomic duplicate guard and a direct lookup for removal.
    _FAV_PREFIX = "FAV#"
    _FAVKEY_PREFIX = "FAVKEY#"
    #: Bound on index pages read to fill one type-filtered page.
    _MAX_FAVORITE_PAGES = 10

    def get_favorites(
        self,
        tenant_id: str,
        user_id: str,
        item_type: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[FavoriteResponse], str | None]:
        """Get user favorites, newest first, optionally of one type.

        A type filter runs after the read, so this keeps reading until the page
        is full (bounded) and resumes from the last row returned, so rows read
        past the page boundary are not skipped. Read errors propagate.
        """
        pk = user_pk(tenant_id, user_id)
        params: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(pk) & Key("SK").begins_with(self._FAV_PREFIX),
            "Limit": limit,
            "ScanIndexForward": True,
        }
        if item_type:
            params["FilterExpression"] = Attr("item_type").eq(item_type)
        last_key = self._favorites_cursor(cursor, pk) if cursor else None

        rows: list[dict[str, Any]] = []
        for _ in range(self._MAX_FAVORITE_PAGES):
            if last_key:
                params["ExclusiveStartKey"] = last_key
            response = self._table.query(**params)
            rows.extend(response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if len(rows) >= limit or not last_key:
                break

        page = rows[:limit]
        if len(rows) > limit:
            last_key = {"PK": page[-1]["PK"], "SK": page[-1]["SK"]}

        favorites = [
            FavoriteResponse(
                favoriteId=item.get("favorite_id", ""),
                itemId=item.get("item_id", ""),
                itemType=item.get("item_type", ""),
                addedAt=item.get("added_at", datetime.now(UTC)),
                metadata=FavoriteMetadata(**item["metadata"]) if item.get("metadata") else None,
            )
            for item in page
        ]
        return favorites, self._encode_cursor(last_key) if last_key else None

    #: Most item ids one lookup may name (one BatchGetItem holds 100 keys).
    MAX_FAVORITE_LOOKUP_IDS = 100
    _BATCH_GET_ATTEMPTS = 5

    def get_favorites_for_items(
        self, tenant_id: str, user_id: str, item_type: str, item_ids: list[str]
    ) -> list[FavoriteResponse]:
        """Which of ``item_ids`` the user has favorited, in the order asked.

        Answers "is this a favorite?" for the items a screen shows, however many
        favorites the user has: one strongly consistent BatchGetItem of the
        ``FAVKEY#`` markers. Reading the first page of the list instead was wrong
        for every item past it. Unprocessed keys are retried; if some are still
        unprocessed the read fails rather than report them as not favorites.
        """
        ids = list(dict.fromkeys(i for i in item_ids if i))
        if len(ids) > self.MAX_FAVORITE_LOOKUP_IDS:
            raise ValidationError(
                f"At most {self.MAX_FAVORITE_LOOKUP_IDS} itemIds per request", field="itemIds"
            )
        if not ids:
            return []
        pk = user_pk(tenant_id, user_id)
        table = self._table.name
        request: dict[str, Any] = {
            table: {
                "Keys": [{"PK": pk, "SK": f"{self._FAVKEY_PREFIX}{item_type}#{i}"} for i in ids],
                "ConsistentRead": True,
            }
        }
        found: dict[str, dict[str, Any]] = {}
        for attempt in range(self._BATCH_GET_ATTEMPTS):
            response = self._dynamodb.batch_get_item(RequestItems=request)
            for item in response.get("Responses", {}).get(table, []):
                found[item["SK"].removeprefix(f"{self._FAVKEY_PREFIX}{item_type}#")] = item
            request = response.get("UnprocessedKeys") or {}
            if not request:
                break
            time.sleep(min(0.05 * 2**attempt, 0.5))
        else:
            raise ClientError(
                {
                    "Error": {
                        "Code": "ProvisionedThroughputExceededException",
                        "Message": "Favorite lookup keys left unprocessed",
                    }
                },
                "BatchGetItem",
            )
        return [self._favorite_from_marker(found[i], i, item_type) for i in ids if i in found]

    @classmethod
    def _favorite_from_marker(
        cls, marker: dict[str, Any], item_id: str, item_type: str
    ) -> FavoriteResponse:
        """A favorite from its marker. Markers written before the marker carried the
        favorite's fields get the time from the favorite's key and the key as the id."""
        added_at = marker.get("added_at")
        if not added_at:
            reverse_ms = int(marker["favorite_sk"].removeprefix(cls._FAV_PREFIX).split("#", 1)[0])
            added_at = datetime.fromtimestamp((9999999999999 - reverse_ms) / 1000, UTC)
        return FavoriteResponse(
            favoriteId=marker.get("favorite_id") or marker["favorite_sk"],
            itemId=item_id,
            itemType=item_type,
            addedAt=added_at,
        )

    def _favorites_cursor(self, cursor: str, pk: str) -> dict[str, Any]:
        """Decode a favorites cursor; it must point inside the caller's own favorites (400)."""
        key = self._decode_cursor(cursor, pk)
        if not key["SK"].startswith(self._FAV_PREFIX):
            raise ValidationError("Invalid pagination cursor", field="cursor")
        return key

    def add_favorite(
        self,
        tenant_id: str,
        user_id: str,
        item_id: str,
        item_type: str,
        metadata: dict[str, Any] | None = None,
    ) -> FavoriteResponse:
        """Add a favorite.

        The favorite row and its lookup marker are written in one transaction
        conditioned on the marker not existing, so concurrent duplicate adds
        cannot both succeed.

        Raises:
            ValueError: ``DUPLICATE_FAVORITE`` if the item is already a favorite.
        """
        now = datetime.now(UTC)
        reverse_ts = str(9999999999999 - int(now.timestamp() * 1000))
        favorite_id = str(uuid.uuid4())
        pk = user_pk(tenant_id, user_id)
        fav_sk = f"{self._FAV_PREFIX}{reverse_ts}#{item_type}#{item_id}"

        item: dict[str, Any] = {
            "PK": pk,
            "SK": fav_sk,
            "favorite_id": favorite_id,
            "user_id": user_id,
            "item_id": item_id,
            "item_type": item_type,
            "added_at": now.isoformat(),
            "entity_type": "USER_FAVORITE",
        }
        if metadata:
            item["metadata"] = metadata
        marker = {
            "PK": pk,
            "SK": f"{self._FAVKEY_PREFIX}{item_type}#{item_id}",
            "favorite_sk": fav_sk,
            # The favorite's own fields, so a lookup by item ids reads markers only.
            "favorite_id": favorite_id,
            "item_id": item_id,
            "item_type": item_type,
            "added_at": now.isoformat(),
            "entity_type": "USER_FAVORITE_KEY",
        }

        try:
            self._table.meta.client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._table.table_name,
                            "Item": marker,
                            "ConditionExpression": "attribute_not_exists(SK)",
                        }
                    },
                    {
                        "Put": {
                            "TableName": self._table.table_name,
                            "Item": item,
                            "ConditionExpression": "attribute_not_exists(SK)",
                        }
                    },
                ]
            )
        except ClientError as exc:
            # The resource-level client serializes the items itself.
            reasons = exc.response.get("CancellationReasons") or []
            if exc.response.get("Error", {}).get("Code") == "TransactionCanceledException" and any(
                r.get("Code") == "ConditionalCheckFailed" for r in reasons
            ):
                raise ValueError("DUPLICATE_FAVORITE") from exc
            raise

        return FavoriteResponse(
            favoriteId=favorite_id,
            itemId=item_id,
            itemType=item_type,
            addedAt=now,
            metadata=FavoriteMetadata(**metadata) if metadata else None,
        )

    def remove_favorite(self, tenant_id: str, user_id: str, item_id: str, item_type: str) -> bool:
        """Remove a favorite and its marker. Returns False if it was not a favorite."""
        pk = user_pk(tenant_id, user_id)
        marker_key = {"PK": pk, "SK": f"{self._FAVKEY_PREFIX}{item_type}#{item_id}"}
        marker = self._table.get_item(Key=marker_key, ConsistentRead=True).get("Item")
        if not marker:
            return False
        # One transaction: deleting the row and then the marker separately left, on a
        # failure in between, a marker with no favorite, and every later add of the
        # item answered 409 DUPLICATE_FAVORITE. The marker must still name the row read
        # above, so a concurrent remove and re-add cannot delete the new favorite.
        try:
            self._table.meta.client.transact_write_items(
                TransactItems=[
                    {
                        "Delete": {
                            "TableName": self._table.table_name,
                            "Key": marker_key,
                            "ConditionExpression": "favorite_sk = :sk",
                            "ExpressionAttributeValues": {":sk": marker["favorite_sk"]},
                        }
                    },
                    {
                        "Delete": {
                            "TableName": self._table.table_name,
                            "Key": {"PK": pk, "SK": marker["favorite_sk"]},
                        }
                    },
                ]
            )
        except ClientError as exc:
            reasons = exc.response.get("CancellationReasons") or []
            if reasons and reasons[0].get("Code") == "ConditionalCheckFailed":
                return False
            raise
        return True

    # =========================================================================
    # Recent Assets Operations
    # =========================================================================

    # Hard cap on retained recent-asset records per user. Re-touching an asset
    # updates its record in place (fixed SK), so the cap only evicts when a
    # NEW asset would exceed it — the oldest record is deleted.
    MAX_RECENT_ASSETS = 50

    _RECENT_ASSET_SK_PREFIX = "RECENT#ASSET#"

    def record_recent_asset(
        self,
        tenant_id: str,
        user_id: str,
        asset_id: str,
        action: str = "viewed",
        name: str = "",
        asset_type: str = "",
    ) -> RecentAssetResponse:
        """Record (upsert) an asset touch for the user's recent-assets list.

        The SK is keyed by asset_id, so re-touching an asset refreshes its
        ``viewed_at``/action in place instead of creating a duplicate. The
        display snapshot (``name``/``asset_type``) is only overwritten when a
        non-empty value is provided — an "edited" touch fired without the
        snapshot must not blank a previously recorded one. After the write the
        list is trimmed to ``MAX_RECENT_ASSETS`` by evicting the oldest
        records.

        Args:
            tenant_id: Tenant ID for isolation
            user_id: User ID
            asset_id: Asset that was touched
            action: How it was touched ("viewed" | "edited")
            name: Display-name snapshot for widget rendering
            asset_type: Media-type snapshot for widget rendering

        Returns:
            The recorded recent-asset entry (with any preserved snapshot)
        """
        now = datetime.now(UTC)

        # ``action`` and ``name`` are DynamoDB reserved words.
        set_parts = [
            "#action = :action",
            "viewed_at = :viewed_at",
            "user_id = :user_id",
            "asset_id = :asset_id",
            "entity_type = :entity_type",
        ]
        expr_names = {"#action": "action"}
        expr_values: dict[str, Any] = {
            ":action": action,
            ":viewed_at": now.isoformat(),
            ":user_id": user_id,
            ":asset_id": asset_id,
            ":entity_type": "USER_RECENT_ASSET",
        }
        if name:
            set_parts.append("#name = :name")
            expr_names["#name"] = "name"
            expr_values[":name"] = name
        if asset_type:
            set_parts.append("asset_type = :asset_type")
            expr_values[":asset_type"] = asset_type

        response = self._table.update_item(
            Key={
                "PK": user_pk(tenant_id, user_id),
                "SK": f"{self._RECENT_ASSET_SK_PREFIX}{asset_id}",
            },
            UpdateExpression="SET " + ", ".join(set_parts),
            ExpressionAttributeNames=expr_names,
            ExpressionAttributeValues=expr_values,
            ReturnValues="ALL_OLD",
        )
        previous = response.get("Attributes") or {}

        # Re-touching an asset already in the list cannot push it past the cap, so
        # the eviction scan (a read of every recent record) runs only for a new one.
        if not previous:
            self._evict_recent_assets_beyond_cap(tenant_id, user_id)

        return RecentAssetResponse(
            assetId=asset_id,
            name=name or str(previous.get("name", "") or ""),
            assetType=asset_type or str(previous.get("asset_type", "") or ""),
            action=action,
            viewedAt=now,
        )

    def get_recent_assets(
        self,
        tenant_id: str,
        user_id: str,
        limit: int = 20,
    ) -> list[RecentAssetResponse]:
        """Get the user's recently touched assets, newest first.

        The list is hard-capped at ``MAX_RECENT_ASSETS`` records, so the whole
        partition slice is read and sorted in memory (SKs are keyed by
        asset_id for dedupe, not by time — recency lives in ``viewed_at``).

        Args:
            tenant_id: Tenant ID for isolation
            user_id: User ID
            limit: Max items to return

        Returns:
            Recent assets sorted by viewed_at descending
        """
        items = self._query_recent_assets(tenant_id, user_id)
        items.sort(key=lambda i: str(i.get("viewed_at", "")), reverse=True)

        return [
            RecentAssetResponse(
                assetId=item.get("asset_id", ""),
                name=item.get("name", ""),
                assetType=item.get("asset_type", ""),
                action=item.get("action", "viewed"),
                viewedAt=item.get("viewed_at", datetime.now(UTC)),
            )
            for item in items[:limit]
        ]

    def _query_recent_assets(self, tenant_id: str, user_id: str) -> list[dict[str, Any]]:
        """Fetch every recent-asset record for the user (bounded by the cap)."""
        items: list[dict[str, Any]] = []
        query_params: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(user_pk(tenant_id, user_id))
            & Key("SK").begins_with(self._RECENT_ASSET_SK_PREFIX),
        }
        while True:
            response = self._table.query(**query_params)
            items.extend(response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return items
            query_params["ExclusiveStartKey"] = last_key

    def _evict_recent_assets_beyond_cap(self, tenant_id: str, user_id: str) -> None:
        """Delete the oldest recent-asset records beyond MAX_RECENT_ASSETS."""
        try:
            items = self._query_recent_assets(tenant_id, user_id)
            overflow = len(items) - self.MAX_RECENT_ASSETS
            if overflow <= 0:
                return
            items.sort(key=lambda i: str(i.get("viewed_at", "")))
            for item in items[:overflow]:
                self._table.delete_item(
                    Key={
                        "PK": user_pk(tenant_id, user_id),
                        "SK": item["SK"],
                    }
                )
        except Exception as e:
            # Eviction is best-effort — a failed trim must not fail the record.
            logger.warning(
                "Failed to trim recent assets", extra={"user_id": user_id, "error": str(e)}
            )

    def remove_recent_asset(self, tenant_id: str, user_id: str, asset_id: str) -> bool:
        """Remove a single recent-asset record (e.g. pruning a deleted asset).

        Idempotent from the caller's perspective — returns whether a record
        actually existed.

        Args:
            tenant_id: Tenant ID for isolation
            user_id: User ID
            asset_id: Asset whose record should be removed

        Returns:
            True if a record was deleted, False if none existed
        """
        try:
            self._table.delete_item(
                Key={
                    "PK": user_pk(tenant_id, user_id),
                    "SK": f"{self._RECENT_ASSET_SK_PREFIX}{asset_id}",
                },
                ConditionExpression="attribute_exists(PK)",
            )
            return True
        except self._dynamodb.meta.client.exceptions.ConditionalCheckFailedException:
            return False

    def clear_recent_assets(self, tenant_id: str, user_id: str) -> int:
        """Delete ALL of the user's recent-asset records (privacy clear).

        Bounded by MAX_RECENT_ASSETS, so a simple per-item delete loop is fine.

        Args:
            tenant_id: Tenant ID for isolation
            user_id: User ID

        Returns:
            Number of records removed
        """
        items = self._query_recent_assets(tenant_id, user_id)
        for item in items:
            self._table.delete_item(
                Key={
                    "PK": user_pk(tenant_id, user_id),
                    "SK": item["SK"],
                }
            )
        return len(items)

    # =========================================================================
    # Cursor Helpers
    # =========================================================================

    def _encode_cursor(self, last_key: dict[str, Any]) -> str:
        """Encode DynamoDB LastEvaluatedKey to cursor string."""
        return base64.urlsafe_b64encode(json.dumps(last_key).encode()).decode()

    def _decode_cursor(self, cursor: str, pk: str) -> dict[str, Any]:
        """Decode a cursor issued for partition ``pk``, or raise a 400.

        A cursor that does not decode, or names another partition, is a client error.
        Before, the decode ran inside the list method's catch-all, so a bad cursor
        came back as an empty 200 page and an infinite list silently ended.
        """
        try:
            key = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        except (ValueError, binascii.Error, UnicodeDecodeError):
            raise ValidationError("Invalid pagination cursor", field="cursor") from None
        if (
            not isinstance(key, dict)
            or set(key) != {"PK", "SK"}
            or key.get("PK") != pk
            or not isinstance(key.get("SK"), str)
        ):
            raise ValidationError("Invalid pagination cursor", field="cursor")
        return key

    # =========================================================================
    # Search State Operations (C.8)
    # =========================================================================
    #
    # A search is an EVENT, not an entity: running the same query twice is two
    # history entries, so there is nothing to upsert and no eviction loop (unlike
    # recent assets, which are keyed by asset for an idempotent upsert). Entries
    # carry a DynamoDB ``ttl`` so history expires server-side.

    #: History entries expire after 90 days. Long enough to be useful, short
    #: enough that a user's search text is not retained indefinitely.
    _SEARCH_HISTORY_TTL_DAYS = 90

    # History and saved-search ids are ``{reverse_epoch_ms}_{uuid}``: the id IS the
    # sort-key suffix, so lists come back newest-first from the key and a single entry
    # is one key operation. History ids used to be a bare uuid behind a timestamp SK,
    # so deleting one entry paged through the whole history to find it; saved-search
    # ids were bare uuids, so a page of ten was an arbitrary ten.

    @staticmethod
    def _new_sortable_id(now: datetime) -> str:
        reverse_ms = 9999999999999 - int(now.timestamp() * 1000)
        return f"{reverse_ms:013d}_{uuid.uuid4()}"

    def record_search_history(
        self,
        tenant_id: str,
        user_id: str,
        query: str,
        profile_id: str | None = None,
        result_count: int | None = None,
        filters: dict[str, Any] | None = None,
    ) -> SearchHistoryEntryResponse:
        """Append an executed search to the caller's history."""
        now = datetime.now(UTC)
        history_id = self._new_sortable_id(now)
        item: dict[str, Any] = {
            "PK": user_pk(tenant_id, user_id),
            "SK": f"SEARCHHIST#{history_id}",
            "entity_type": "USER_SEARCH_HISTORY",
            "history_id": history_id,
            "user_id": user_id,
            "query": query,
            "executed_at": now.isoformat(),
            # Epoch seconds, the DynamoDB TTL contract.
            "ttl": int(now.timestamp()) + self._SEARCH_HISTORY_TTL_DAYS * 86400,
        }
        if profile_id:
            item["profile_id"] = profile_id
        if result_count is not None:
            item["result_count"] = result_count
        if filters:
            item["filters"] = _to_dynamo(filters)

        self._table.put_item(Item=item)

        return SearchHistoryEntryResponse(
            historyId=history_id,
            query=query,
            profileId=profile_id,
            resultCount=result_count,
            filters=filters or {},
            executedAt=now,
        )

    def get_search_history(
        self, tenant_id: str, user_id: str, limit: int = 25, cursor: str | None = None
    ) -> tuple[list[SearchHistoryEntryResponse], str | None]:
        """Read the caller's search history, newest first, without expired entries.

        DynamoDB deletes TTL-expired items only eventually (typically within days),
        so they are filtered here; history past its retention must not be shown.
        The filter runs in code rather than as a FilterExpression so that ``limit``
        counts entries returned, not entries read.
        """
        pk = user_pk(tenant_id, user_id)
        now_epoch = int(datetime.now(UTC).timestamp())
        params: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(pk) & Key("SK").begins_with("SEARCHHIST#"),
            "Limit": limit,
        }
        if cursor:
            params["ExclusiveStartKey"] = self._decode_cursor(cursor, pk)

        entries: list[SearchHistoryEntryResponse] = []
        while True:
            response = self._table.query(**params)
            for item in response.get("Items", []):
                ttl = item.get("ttl")
                if ttl is not None and int(ttl) <= now_epoch:
                    continue
                entries.append(self._history_from_item(item))
                if len(entries) == limit:
                    return entries, self._encode_cursor({"PK": item["PK"], "SK": item["SK"]})
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return entries, None
            params["ExclusiveStartKey"] = last_key

    @staticmethod
    def _history_from_item(item: dict[str, Any]) -> SearchHistoryEntryResponse:
        return SearchHistoryEntryResponse(
            historyId=item.get("history_id", ""),
            query=item.get("query", ""),
            profileId=item.get("profile_id"),
            resultCount=(
                int(item["result_count"]) if item.get("result_count") is not None else None
            ),
            filters=dict(item.get("filters") or {}),
            executedAt=item.get("executed_at"),
        )

    def delete_search_history_entry(self, tenant_id: str, user_id: str, history_id: str) -> bool:
        """Delete one history entry. False when it does not exist."""
        try:
            self._table.delete_item(
                Key={"PK": user_pk(tenant_id, user_id), "SK": f"SEARCHHIST#{history_id}"},
                ConditionExpression="attribute_exists(SK)",
            )
        except ClientError as exc:
            if _is_conditional_failure(exc):
                return False
            raise
        return True

    def clear_search_history(self, tenant_id: str, user_id: str) -> int:
        """Delete every history entry for the caller. Returns the count removed.

        A failure propagates. It used to be logged and swallowed, so a partial clear
        answered 204 and the user was told their history was gone when it was not.
        Retrying is safe: deleting an already-deleted key is a no-op.
        """
        pk = user_pk(tenant_id, user_id)
        deleted = 0
        params: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(pk) & Key("SK").begins_with("SEARCHHIST#"),
            "ProjectionExpression": "PK, SK",
        }
        while True:
            response = self._table.query(**params)
            items = response.get("Items", [])
            if items:
                with self._table.batch_writer() as batch:
                    for item in items:
                        batch.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})
                deleted += len(items)
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return deleted
            params["ExclusiveStartKey"] = last_key

    # ---- Saved searches ----------------------------------------------------

    def create_saved_search(
        self,
        tenant_id: str,
        user_id: str,
        name: str,
        query: str,
        profile_id: str | None = None,
        filters: dict[str, Any] | None = None,
    ) -> SavedSearchResponse:
        """Create a personal saved search."""
        now = datetime.now(UTC)
        saved_id = self._new_sortable_id(now)
        item: dict[str, Any] = {
            "PK": user_pk(tenant_id, user_id),
            "SK": f"SAVEDSEARCH#{saved_id}",
            "entity_type": "USER_SAVED_SEARCH",
            "saved_search_id": saved_id,
            "user_id": user_id,
            "name": name,
            "query": query,
            "created_at": now.isoformat(),
        }
        if profile_id:
            item["profile_id"] = profile_id
        if filters:
            item["filters"] = _to_dynamo(filters)
        self._table.put_item(Item=item)
        return SavedSearchResponse(
            savedSearchId=saved_id,
            name=name,
            query=query,
            profileId=profile_id,
            filters=filters or {},
            createdAt=now,
        )

    def _saved_search_to_response(self, item: dict[str, Any]) -> SavedSearchResponse:
        return SavedSearchResponse(
            savedSearchId=item.get("saved_search_id", ""),
            name=item.get("name", ""),
            query=item.get("query", ""),
            profileId=item.get("profile_id"),
            filters=dict(item.get("filters") or {}),
            createdAt=item.get("created_at"),
            updatedAt=item.get("updated_at"),
        )

    def list_saved_searches(
        self, tenant_id: str, user_id: str, limit: int = 50, cursor: str | None = None
    ) -> tuple[list[SavedSearchResponse], str | None]:
        """List the caller's saved searches, newest first."""
        pk = user_pk(tenant_id, user_id)
        params: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(pk) & Key("SK").begins_with("SAVEDSEARCH#"),
            "Limit": limit,
        }
        if cursor:
            params["ExclusiveStartKey"] = self._decode_cursor(cursor, pk)
        response = self._table.query(**params)
        searches = [self._saved_search_to_response(i) for i in response.get("Items", [])]
        last_key = response.get("LastEvaluatedKey")
        return searches, self._encode_cursor(last_key) if last_key else None

    def delete_saved_search(self, tenant_id: str, user_id: str, saved_search_id: str) -> bool:
        """Delete a saved search. False when it did not exist."""
        try:
            self._table.delete_item(
                Key={"PK": user_pk(tenant_id, user_id), "SK": f"SAVEDSEARCH#{saved_search_id}"},
                ConditionExpression="attribute_exists(SK)",
            )
        except ClientError as exc:
            if _is_conditional_failure(exc):
                return False
            raise
        return True

    # =========================================================================
    # Space preferences
    # =========================================================================
    #
    # PK=TENANT#{t}#USER#{u}  SK=SPACEPREF#{spaceId}#{key}. The Space id is NOT in the
    # partition key: the erase worker deletes one partition per person, so every
    # preference goes with it. Neither the Space id nor the key holds a ``#``, so the
    # prefix ``SPACEPREF#{spaceId}#`` names one Space exactly. Every read is a get or a
    # query on one partition; nothing scans. The value is stored as a JSON string, so
    # numbers, key order and nulls come back as written.

    @staticmethod
    def _space_pref_sk(space_id: str, key: str) -> str:
        return f"SPACEPREF#{space_id}#{key}"

    @staticmethod
    def _space_pref_view(space_id: str, item: dict[str, Any]) -> dict[str, Any]:
        return {
            "spaceId": space_id,
            "key": item["SK"].split("#", 2)[2],
            "value": json.loads(item["value_json"]),
            "updatedAt": item.get("updated_at"),
        }

    def _space_pref_count(self, pk: str, space_id: str) -> int:
        """How many items the person holds in one Space: a counted prefix query."""
        params: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(pk)
            & Key("SK").begins_with(self._space_pref_sk(space_id, "")),
            "Select": "COUNT",
            "ConsistentRead": True,
        }
        total = 0
        while True:
            response = self._table.query(**params)
            total += response["Count"]
            if not response.get("LastEvaluatedKey"):
                return total
            params["ExclusiveStartKey"] = response["LastEvaluatedKey"]

    def put_space_preference(
        self, tenant_id: str, user_id: str, space_id: str, key: str, value: Any
    ) -> dict[str, Any]:
        """Write one item. 413 over 16 KB; 409 when it would be the 201st in the Space.

        An overwrite is not counted. shortcut: the count and the write are two calls, so
        two concurrent first writes can end one over the cap; a counter item would close it.
        """
        try:
            encoded = json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            raise ValidationError("The value must be JSON", field="value") from None
        if len(encoded.encode("utf-8")) > SPACE_PREF_MAX_BYTES:
            raise PayloadTooLargeError(
                f"A preference holds at most {SPACE_PREF_MAX_BYTES} bytes of JSON"
            )
        pk = user_pk(tenant_id, user_id)
        sk = self._space_pref_sk(space_id, key)
        exists = "Item" in self._table.get_item(Key={"PK": pk, "SK": sk}, ConsistentRead=True)
        if not exists and self._space_pref_count(pk, space_id) >= SPACE_PREF_MAX_ITEMS:
            raise ConflictError(
                f"A Space holds at most {SPACE_PREF_MAX_ITEMS} preferences per person"
            )
        item = {
            "PK": pk,
            "SK": sk,
            "entity_type": "USER_SPACE_PREFERENCE",
            "user_id": user_id,
            "value_json": encoded,
            "updated_at": datetime.now(UTC).isoformat(),
        }
        self._table.put_item(Item=item)
        return self._space_pref_view(space_id, item)

    def get_space_preference(
        self, tenant_id: str, user_id: str, space_id: str, key: str
    ) -> dict[str, Any] | None:
        """One item by key, or None."""
        response = self._table.get_item(
            Key={"PK": user_pk(tenant_id, user_id), "SK": self._space_pref_sk(space_id, key)},
            ConsistentRead=True,
        )
        item = response.get("Item")
        return self._space_pref_view(space_id, item) if item else None

    def list_space_preferences(
        self,
        tenant_id: str,
        user_id: str,
        space_id: str,
        prefix: str = "",
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """A Space's items whose key starts with ``prefix``, in key order, one page."""
        pk = user_pk(tenant_id, user_id)
        sk_prefix = self._space_pref_sk(space_id, prefix)
        params: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(pk) & Key("SK").begins_with(sk_prefix),
            "Limit": limit + 1,
            "ConsistentRead": True,
        }
        if cursor:
            start = self._decode_cursor(cursor, pk)
            # A cursor issued for another Space or prefix must not steer this query.
            if not start["SK"].startswith(sk_prefix):
                raise ValidationError("Invalid pagination cursor", field="cursor")
            params["ExclusiveStartKey"] = start
        items = self._table.query(**params).get("Items", [])
        page = items[:limit]
        next_cursor = (
            self._encode_cursor({"PK": pk, "SK": page[-1]["SK"]}) if len(items) > limit else None
        )
        return [self._space_pref_view(space_id, i) for i in page], next_cursor

    def delete_space_preference(
        self, tenant_id: str, user_id: str, space_id: str, key: str
    ) -> bool:
        """Delete one item. False when it did not exist."""
        try:
            self._table.delete_item(
                Key={"PK": user_pk(tenant_id, user_id), "SK": self._space_pref_sk(space_id, key)},
                ConditionExpression="attribute_exists(SK)",
            )
        except ClientError as exc:
            if _is_conditional_failure(exc):
                return False
            raise
        return True
