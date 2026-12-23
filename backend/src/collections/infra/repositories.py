"""Collections core repository — DynamoDB single-table access.

Row layout and rules: ``openwiki/records/specs/collections-redesign/design.md`` (Data model,
Access). Key construction is in :mod:`domain.keys`. Items are in :mod:`infra.item_repository`;
favorites, types and rules are in :mod:`infra.aux_repositories`.

Properties every method here keeps:

* Every partition key starts with ``TENANT#{tenantId}`` of the repository's tenant.
* A row is written with a condition (``version``, a status, or existence), never blindly over a
  row that may have changed.
* A grant is changed one key at a time (``SET grants.users.#id = :grant``), so two concurrent
  shares or a share racing a revoke cannot undo each other. The by-grantee index row is written
  in the same transaction.
* Queries use a key condition and page with a resume token. Nothing scans.
"""

from __future__ import annotations

from typing import Any

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from domain import keys
from domain.errors import (
    CollectionIdConflictError,
    CollectionNotFoundError,
    CollectionStateError,
    VersionConflictError,
)
from domain.models import (
    GRANT_MAP_BY_KIND,
    Collection,
    CollectionStatus,
    Grant,
    GranteeKind,
    Owner,
    Page,
)
from infra.table import (
    TRANSACTION_LIMIT,
    Expression,
    TenantTable,
    from_dynamo,
    is_condition_failure,
    strip_keys,
    to_dynamo,
)

_PARENT_KEYS = ("PK", "SK", keys.PARENT_PK, keys.PARENT_SK)
_OWNER_KEYS = ("PK", "SK", keys.OWNER_PK, keys.INDEX_COLLECTION_SK)
_GRANTEE_KEYS = ("PK", "SK", keys.GRANTEE_PK, keys.INDEX_COLLECTION_SK)

#: Attributes ``update`` may change. Grants, owner, status and path have their own methods.
_UPDATABLE = frozenset(
    {"name", "description", "metadata", "block_version", "cover", "inherit", "type_id"}
)
_MAX_HARD_DELETE_ATTEMPTS = 5
#: Set on a deleted root when its purge starts. From then on the root cannot be recovered.
PURGE_STARTED_AT = "purge_started_at"


class CollectionRepository(TenantTable):
    """Core rows, grants and the grantee index rows."""

    # --- row construction ---

    def _core_key(self, collection_id: str) -> dict[str, str]:
        return {"PK": keys.collection_pk(self.tenant_id, collection_id), "SK": keys.CORE_SK}

    def _core_row(self, collection: Collection) -> dict[str, Any]:
        return {
            **self._core_key(collection.collection_id),
            keys.PARENT_PK: keys.parent_key(self.tenant_id, collection.parent_id),
            keys.PARENT_SK: keys.name_key(collection.name, collection.collection_id),
            keys.OWNER_PK: keys.owner_key(
                self.tenant_id, collection.owner.kind.value, collection.owner.id
            ),
            keys.INDEX_COLLECTION_SK: collection.collection_id,
            **collection.model_dump(mode="json", exclude_none=True),
        }

    def _hydrate(self, row: dict[str, Any]) -> Collection:
        return Collection.model_validate(strip_keys(from_dynamo(row)))

    def _grantee_row(self, collection_id: str, grant: Grant) -> dict[str, Any]:
        return {
            **self._grantee_key(collection_id, grant.grantee_id),
            keys.GRANTEE_PK: keys.grantee_pk(self.tenant_id, grant.grantee_id),
            keys.INDEX_COLLECTION_SK: collection_id,
            "tenant_id": self.tenant_id,
            "collection_id": collection_id,
            "grantee_kind": grant.grantee_kind.value,
            "grantee_id": grant.grantee_id,
        }

    def _grantee_key(self, collection_id: str, grantee_id: str) -> dict[str, str]:
        return {
            "PK": keys.grantee_pk(self.tenant_id, grantee_id),
            "SK": keys.grant_sk(collection_id),
        }

    # --- reads ---

    def get(self, collection_id: str, *, consistent: bool = True) -> Collection | None:
        response = self._table.get_item(
            Key=self._core_key(collection_id), ConsistentRead=consistent
        )
        row = response.get("Item")
        return self._hydrate(row) if row else None

    def require(self, collection_id: str, *, consistent: bool = True) -> Collection:
        collection = self.get(collection_id, consistent=consistent)
        if collection is None:
            raise CollectionNotFoundError()
        return collection

    def get_many(self, collection_ids: list[str]) -> dict[str, Collection]:
        """Core rows by id; ids with no row are absent. A whole path reads in one batch."""
        unique = list(dict.fromkeys(collection_ids))
        rows = self.batch_get([self._core_key(c) for c in unique])
        return {c.collection_id: c for c in (self._hydrate(row) for row in rows)}

    def list_children(
        self,
        parent_id: str | None,
        *,
        limit: int = 100,
        token: str | None = None,
        include_deleted: bool = False,
    ) -> Page[Collection]:
        """Children of ``parent_id`` (``None`` = root level) by name. Rows carry the grants."""
        rows, next_token = self.query_page(
            key_condition=Key(keys.PARENT_PK).eq(keys.parent_key(self.tenant_id, parent_id)),
            key_attrs=_PARENT_KEYS,
            index_name="by-parent",
            limit=limit,
            token=token,
            accept=None
            if include_deleted
            else lambda row: row.get("status") != CollectionStatus.DELETED.value,
        )
        return Page([self._hydrate(r) for r in rows], next_token)

    def list_by_owner(
        self, owner: Owner, *, limit: int = 100, token: str | None = None
    ) -> Page[str]:
        """Ids of the collections ``owner`` owns (rehoming)."""
        rows, next_token = self.query_page(
            key_condition=Key(keys.OWNER_PK).eq(
                keys.owner_key(self.tenant_id, owner.kind.value, owner.id)
            ),
            key_attrs=_OWNER_KEYS,
            index_name="by-owner",
            limit=limit,
            token=token,
        )
        return Page([keys.collection_id_from_pk(r["PK"]) for r in rows], next_token)

    def list_by_grantee(
        self, grantee_id: str, *, limit: int = 100, token: str | None = None
    ) -> Page[str]:
        """Ids of the collections that hold a grant for ``grantee_id`` (a user or a team)."""
        rows, next_token = self.query_page(
            key_condition=Key(keys.GRANTEE_PK).eq(keys.grantee_pk(self.tenant_id, grantee_id)),
            key_attrs=_GRANTEE_KEYS,
            index_name="by-grantee",
            limit=limit,
            token=token,
        )
        return Page([r["SK"].removeprefix(keys.GRANT_SK_PREFIX) for r in rows], next_token)

    # --- create / update ---

    def create(self, collection: Collection) -> Collection:
        """Write a new core row at ``version`` 1.

        User and team grants are added afterwards with :meth:`set_grant`, which writes their
        by-grantee rows. A tenant-wide grant has no such row, so it may be on the row from the
        start: a collection a pipeline creates as itself must be shared with everyone in the
        same write, or a failure between two writes leaves it unreachable.

        Raises:
            CollectionIdConflictError: a row with this id exists.
        """
        if collection.tenant_id != self.tenant_id:
            raise ValueError("collection belongs to another tenant")
        if collection.grants.users or collection.grants.teams:
            raise ValueError(
                "create a collection without user or team grants and add them with set_grant"
            )
        stored = collection.model_copy(update={"version": 1})
        try:
            self._table.put_item(
                Item=to_dynamo(self._core_row(stored)),
                ConditionExpression="attribute_not_exists(PK)",
            )
        except ClientError as error:
            if is_condition_failure(error):
                raise CollectionIdConflictError() from error
            raise
        return stored

    def _bump(self, expr: Expression, updated_by: str) -> None:
        version = expr.name("version")
        expr.set_expression(f"{version} = {version} + {expr.value(1)}")
        expr.set("updated_at", self._clock())
        expr.set("updated_by", updated_by)

    def _explain_failed_write(self, collection_id: str, what: str = "version") -> Exception:
        """Why a conditional write failed: the row is gone, or its guard no longer holds."""
        if self.get(collection_id) is None:
            return CollectionNotFoundError()
        return VersionConflictError(f"Collection {what} was changed by another request")

    def _update_core(self, collection_id: str, expr: Expression, condition: str) -> Collection:
        try:
            response = self._table.update_item(
                Key=self._core_key(collection_id),
                ReturnValues="ALL_NEW",
                **expr.params(condition),
            )
        except ClientError as error:
            if is_condition_failure(error):
                raise self._explain_failed_write(collection_id) from error
            raise
        return self._hydrate(response["Attributes"])

    def _write_versioned(
        self, collection_id: str, expr: Expression, expected_version: int, updated_by: str
    ) -> Collection:
        self._bump(expr, updated_by)
        condition = (
            f"attribute_exists(PK) AND {expr.name('version')} = {expr.value(expected_version)}"
        )
        return self._update_core(collection_id, expr, condition)

    def update(
        self,
        collection_id: str,
        *,
        expected_version: int,
        changes: dict[str, Any],
        updated_by: str,
    ) -> Collection:
        """Change fields of the row if its ``version`` is still ``expected_version``.

        ``changes`` may name ``name``, ``description``, ``metadata``, ``cover``, ``inherit``,
        ``type_id``; a ``None`` value removes the attribute.

        Raises:
            CollectionNotFoundError: no such row.
            VersionConflictError: the row changed since ``expected_version``.
        """
        unknown = set(changes) - _UPDATABLE
        if unknown:
            raise ValueError(f"not updatable here: {sorted(unknown)}")
        expr = Expression()
        for attribute, value in changes.items():
            if value is None:
                expr.remove(attribute)
            else:
                expr.set(attribute, value)
        if changes.get("name") is not None:
            expr.set(keys.PARENT_SK, keys.name_key(changes["name"], collection_id))
        return self._write_versioned(collection_id, expr, expected_version, updated_by)

    def move(
        self,
        collection_id: str,
        *,
        expected_version: int,
        parent_id: str | None,
        path: list[str],
        updated_by: str,
        guards: dict[str, int] | None = None,
    ) -> Collection:
        """Re-parent a collection. Bumps ``path_version`` so the descendants' rewrite is ordered.

        ``guards`` maps the destination and each of its ancestors to the ``version`` the caller
        read them at. With guards the write is one transaction that also checks every guard row,
        so two moves that would close a cycle between them cannot both commit: each move bumps
        the ``version`` of the row it moves, and the other's guard on that row then fails. At
        most ``TRANSACTION_LIMIT - 1`` guards fit (a path is shorter than the safety depth).

        Raises:
            CollectionNotFoundError: no such row.
            VersionConflictError: the row, or a guard row, changed since it was read.
        """
        expr = Expression()
        if parent_id is None:
            expr.remove("parent_id")
        else:
            expr.set("parent_id", parent_id)
        expr.set(keys.PARENT_PK, keys.parent_key(self.tenant_id, parent_id))
        expr.set("path", path)
        path_version = expr.name("path_version")
        expr.set_expression(f"{path_version} = {path_version} + {expr.value(1)}")
        if not guards:
            return self._write_versioned(collection_id, expr, expected_version, updated_by)

        if len(guards) >= TRANSACTION_LIMIT:
            raise ValueError("too many guard rows for one transaction")
        self._bump(expr, updated_by)
        condition = (
            f"attribute_exists(PK) AND {expr.name('version')} = {expr.value(expected_version)}"
        )
        actions: list[dict[str, Any]] = [
            {
                "Update": {
                    "TableName": self.table_name,
                    "Key": self._core_key(collection_id),
                    **expr.params(condition),
                }
            }
        ]
        for guard_id, guard_version in guards.items():
            actions.append(
                {
                    "ConditionCheck": {
                        "TableName": self.table_name,
                        "Key": self._core_key(guard_id),
                        "ConditionExpression": "attribute_exists(PK) AND #v = :v",
                        "ExpressionAttributeNames": {"#v": "version"},
                        "ExpressionAttributeValues": {":v": guard_version},
                    }
                }
            )
        try:
            self._transact(actions)
        except ClientError as error:
            if is_condition_failure(error):
                raise self._explain_failed_write(collection_id, "or its destination") from error
            raise
        return self.require(collection_id)

    def rewrite_path(
        self,
        collection_id: str,
        *,
        expected: Collection,
        path: list[str],
        path_version: int,
        updated_by: str,
        guard: Collection | None = None,
    ) -> bool:
        """Set a descendant's path, only while the row still holds what ``expected`` read.

        The write is conditional on the row's ``path`` and ``path_version`` being the ones in
        ``expected``, so a descendant that was moved elsewhere (or rewritten by another worker)
        after it was read is left alone. ``path_version`` never decreases: the row gets the
        larger of its own and ``path_version``.

        ``guard`` is the moved ancestor the new path was computed from. With it the write is one
        transaction that also checks the ancestor's ``version``, so a worker that read the
        ancestor before a second move cannot write the old position after the new one.

        Returns ``False`` when a condition failed (the caller re-reads and decides). Raises
        ``CollectionNotFoundError`` when the row is gone.
        """
        expr = Expression()
        expr.set("path", path)
        expr.set("path_version", max(expected.path_version, path_version))
        # A rewrite that lands clears a block an earlier, too deep, move left behind.
        expr.remove("path_rewrite_blocked")
        self._bump(expr, updated_by)
        condition = (
            f"attribute_exists(PK) AND {expr.name('path')} = {expr.value(expected.path)} "
            f"AND {expr.name('path_version')} = {expr.value(expected.path_version)}"
        )
        try:
            if guard is None:
                self._table.update_item(Key=self._core_key(collection_id), **expr.params(condition))
                return True
            self._transact(
                [
                    {
                        "Update": {
                            "TableName": self.table_name,
                            "Key": self._core_key(collection_id),
                            **expr.params(condition),
                        }
                    },
                    {
                        "ConditionCheck": {
                            "TableName": self.table_name,
                            "Key": self._core_key(guard.collection_id),
                            "ConditionExpression": "attribute_exists(PK) AND #v = :v",
                            "ExpressionAttributeNames": {"#v": "version"},
                            "ExpressionAttributeValues": {":v": guard.version},
                        }
                    },
                ]
            )
        except ClientError as error:
            if not is_condition_failure(error):
                raise
            if self.get(collection_id) is None:
                raise CollectionNotFoundError() from error
            return False
        return True

    def mark_path_rewrite_blocked(
        self, collection_id: str, *, expected: Collection, updated_by: str
    ) -> bool:
        """Flag a descendant whose rewritten path would pass the safety depth.

        The row keeps its old ``path``. Conditional on the ``path`` and ``path_version`` that
        were read, like :meth:`rewrite_path`. The version is bumped so the relay emits
        ``CollectionAccessChanged`` carrying the flag. ``False`` when a condition failed.
        """
        expr = Expression()
        expr.set("path_rewrite_blocked", True)
        self._bump(expr, updated_by)
        condition = (
            f"attribute_exists(PK) AND {expr.name('path')} = {expr.value(expected.path)} "
            f"AND {expr.name('path_version')} = {expr.value(expected.path_version)}"
        )
        try:
            self._table.update_item(Key=self._core_key(collection_id), **expr.params(condition))
        except ClientError as error:
            if not is_condition_failure(error):
                raise
            if self.get(collection_id) is None:
                raise CollectionNotFoundError() from error
            return False
        return True

    # --- grants ---

    def _transact(self, actions: list[dict[str, Any]]) -> None:
        self._client.transact_write_items(TransactItems=actions)

    def set_grant(self, collection_id: str, grant: Grant, *, updated_by: str) -> None:
        """Set one grant (add or replace) and its by-grantee row in one transaction.

        Only ``grants.<kind>.<granteeId>`` is written, so grants for other grantees, written
        concurrently, are untouched. Bumps ``version``. A tenant-wide grant has no grantee row
        (there is nobody to clean up after).

        Raises:
            CollectionNotFoundError: no such row.
        """
        grant_map = GRANT_MAP_BY_KIND[grant.grantee_kind]
        expr = Expression()
        expr.set(
            ("grants", grant_map, grant.grantee_id),
            grant.model_dump(mode="json", exclude_none=True),
        )
        self._bump(expr, updated_by)
        condition = f"attribute_exists(PK) AND attribute_exists({expr.path('grants', grant_map)})"
        actions: list[dict[str, Any]] = [
            {
                "Update": {
                    "TableName": self.table_name,
                    "Key": self._core_key(collection_id),
                    **expr.params(condition),
                }
            }
        ]
        if grant.grantee_kind is not GranteeKind.TENANT:
            actions.append(
                {
                    "Put": {
                        "TableName": self.table_name,
                        "Item": to_dynamo(self._grantee_row(collection_id, grant)),
                    }
                }
            )
        try:
            self._transact(actions)
        except ClientError as error:
            if not is_condition_failure(error):
                raise
            if self.get(collection_id) is None:
                raise CollectionNotFoundError() from error
            raise CollectionStateError(
                "Collection has no grants map", error_code="COLLECTION_CORRUPT"
            ) from error

    def remove_grant(
        self,
        collection_id: str,
        kind: GranteeKind,
        grantee_id: str,
        *,
        updated_by: str,
        reason: str | None = None,
    ) -> bool:
        """Remove one grant and its by-grantee row in one transaction.

        ``reason`` (``member_removed``, ``user_deleted`` or ``team_deleted``) is stored on the
        core row as ``last_grant_revoked_reason`` in the same update, and the relay reads it for
        ``CollectionGrantRevoked`` (``manual`` when absent). Every removal sets or clears it, so
        a removal never reports an earlier one's reason.

        Returns ``False`` (and writes nothing) when the grantee holds no grant, so a retry or a
        cleanup that races a revoke is harmless.

        Raises:
            CollectionNotFoundError: no such row.
        """
        grant_map = GRANT_MAP_BY_KIND[kind]
        expr = Expression()
        expr.remove("grants", grant_map, grantee_id)
        if reason:
            expr.set("last_grant_revoked_reason", reason)
        else:
            expr.remove("last_grant_revoked_reason")
        self._bump(expr, updated_by)
        condition = f"attribute_exists({expr.path('grants', grant_map, grantee_id)})"
        actions: list[dict[str, Any]] = [
            {
                "Update": {
                    "TableName": self.table_name,
                    "Key": self._core_key(collection_id),
                    **expr.params(condition),
                }
            }
        ]
        if kind is not GranteeKind.TENANT:
            actions.append(
                {
                    "Delete": {
                        "TableName": self.table_name,
                        "Key": self._grantee_key(collection_id, grantee_id),
                    }
                }
            )
        try:
            self._transact(actions)
        except ClientError as error:
            if not is_condition_failure(error):
                raise
            if self.get(collection_id) is None:
                raise CollectionNotFoundError() from error
            return False
        return True

    def remove_grantee_row(self, collection_id: str, grantee_id: str) -> None:
        """Delete a by-grantee row on its own (its collection is gone or no longer lists the grant)."""
        self._table.delete_item(Key=self._grantee_key(collection_id, grantee_id))

    # --- cover ---

    def reset_cover_slots(self, collection_id: str, asset_id: str, *, updated_by: str) -> list[str]:
        """Set every cover slot that shows ``asset_id`` back to ``auto``; returns the slots reset.

        One conditional update per slot (the slot must still name the asset), so a cover changed
        in between is left alone and a replay finds nothing to do. Each write bumps ``version``
        so the index and the relay see it. A missing collection resets nothing.
        """
        collection = self.get(collection_id)
        if collection is None:
            return []
        reset: list[str] = []
        for slot, entry in collection.cover.items():
            if not isinstance(entry, dict) or entry.get("source") != "asset":
                continue
            id_attr = next((a for a in ("assetId", "asset_id") if entry.get(a) == asset_id), None)
            if id_attr is None:
                continue
            expr = Expression()
            expr.set(("cover", slot), {"source": "auto"})
            self._bump(expr, updated_by)
            condition = (
                f"attribute_exists(PK) AND {expr.path('cover', slot, id_attr)} = "
                f"{expr.value(asset_id)} AND {expr.path('cover', slot, 'source')} = "
                f"{expr.value('asset')}"
            )
            try:
                self._table.update_item(Key=self._core_key(collection_id), **expr.params(condition))
            except ClientError as error:
                if is_condition_failure(error):
                    continue
                raise
            reset.append(slot)
        return reset

    # --- ownership ---

    def change_owner(
        self,
        collection_id: str,
        new_owner: Owner,
        *,
        updated_by: str,
        expected_version: int | None = None,
        expected_owner: Owner | None = None,
        reason: str | None = None,
    ) -> Collection:
        """Hand the collection to ``new_owner``.

        ``reason`` is stored as ``owner_change_reason`` and read by the relay for the
        ``CollectionOwnerChanged`` event (``transfer`` when absent). It is removed when not
        given, so a later change never reports an earlier change's reason.

        Guarded by ``expected_version`` (a person's transfer) or ``expected_owner`` (rehoming:
        replaying it after it ran fails the guard instead of overwriting a later transfer).
        At least one guard is required.
        """
        if expected_version is None and expected_owner is None:
            raise ValueError("change_owner needs expected_version or expected_owner")
        expr = Expression()
        expr.set("owner", new_owner.model_dump(mode="json"))
        expr.set(keys.OWNER_PK, keys.owner_key(self.tenant_id, new_owner.kind.value, new_owner.id))
        if reason:
            expr.set("owner_change_reason", reason)
        else:
            expr.remove("owner_change_reason")
        self._bump(expr, updated_by)
        guards = ["attribute_exists(PK)"]
        if expected_version is not None:
            guards.append(f"{expr.name('version')} = {expr.value(expected_version)}")
        if expected_owner is not None:
            old = keys.owner_key(self.tenant_id, expected_owner.kind.value, expected_owner.id)
            guards.append(f"{expr.name(keys.OWNER_PK)} = {expr.value(old)}")
        try:
            response = self._table.update_item(
                Key=self._core_key(collection_id),
                ReturnValues="ALL_NEW",
                **expr.params(" AND ".join(guards)),
            )
        except ClientError as error:
            if is_condition_failure(error):
                raise self._explain_failed_write(collection_id, "owner") from error
            raise
        return self._hydrate(response["Attributes"])

    # --- lifecycle ---

    def _set_status(
        self,
        collection_id: str,
        *,
        from_status: CollectionStatus,
        to_status: CollectionStatus,
        actor: str,
    ) -> Collection:
        expr = Expression()
        expr.set("status", to_status.value)
        if to_status is CollectionStatus.DELETED:
            expr.set("deleted_at", self._clock())
            expr.set("deleted_by", actor)
        else:
            expr.remove("deleted_at")
            expr.remove("deleted_by")
        self._bump(expr, actor)
        condition = (
            f"attribute_exists(PK) AND {expr.name('status')} = {expr.value(from_status.value)}"
        )
        if to_status is CollectionStatus.ACTIVE:
            # A purge that has started is not undone: it may already have removed items.
            condition += f" AND attribute_not_exists({expr.name(PURGE_STARTED_AT)})"
        try:
            response = self._table.update_item(
                Key=self._core_key(collection_id),
                ReturnValues="ALL_NEW",
                **expr.params(condition),
            )
        except ClientError as error:
            if not is_condition_failure(error):
                raise
            current = self._table.get_item(
                Key=self._core_key(collection_id), ConsistentRead=True
            ).get("Item")
            if current is None:
                raise CollectionNotFoundError() from error
            if to_status is CollectionStatus.ACTIVE and PURGE_STARTED_AT in current:
                raise CollectionStateError(
                    "This collection is being purged and can no longer be recovered",
                    error_code="COLLECTION_PURGING",
                ) from error
            if to_status is CollectionStatus.DELETED:
                raise CollectionStateError(
                    "Collection is already deleted", error_code="COLLECTION_ALREADY_DELETED"
                ) from error
            raise CollectionStateError(
                "Collection is not deleted", error_code="COLLECTION_NOT_DELETED"
            ) from error
        return self._hydrate(response["Attributes"])

    # --- cover ---

    def set_cover_slot(
        self, collection_id: str, slot: str, entry: dict[str, Any], *, updated_by: str
    ) -> tuple[Collection, dict[str, Any] | None]:
        """Set one slot of ``cover`` and return the row after the write and the slot's old entry.

        Only ``cover.<slot>`` is written, so a concurrent write to another slot, to the name or
        to a grant is untouched, and the old entry comes from the same atomic write (a reclaim
        decision never rests on a separate read). Bumps ``version``. The row must be active.

        Raises:
            CollectionNotFoundError: no such row.
            CollectionStateError: the collection is deleted.
        """
        stamp = self._clock()
        # The map exists on every row this service wrote. A row without it takes the whole-map
        # form once; the third attempt covers a writer that created the map in between.
        for whole_map in (False, True, False):
            expr = Expression()
            status = f"{expr.name('status')} = {expr.value(CollectionStatus.ACTIVE.value)}"
            cover = expr.name("cover")
            if whole_map:
                expr.set("cover", {slot: entry})
                guard = f"attribute_exists(PK) AND {status} AND attribute_not_exists({cover})"
            else:
                expr.set(("cover", slot), entry)
                guard = f"attribute_exists(PK) AND {status} AND attribute_exists({cover})"
            version = expr.name("version")
            expr.set_expression(f"{version} = {version} + {expr.value(1)}")
            expr.set("updated_at", stamp)
            expr.set("updated_by", updated_by)
            try:
                response = self._table.update_item(
                    Key=self._core_key(collection_id),
                    ReturnValues="ALL_OLD",
                    **expr.params(guard),
                )
            except ClientError as error:
                if is_condition_failure(error):
                    continue
                raise
            old = self._hydrate(response["Attributes"])
            new = old.model_copy(
                update={
                    "cover": {**old.cover, slot: from_dynamo(to_dynamo(entry))},
                    "version": old.version + 1,
                    "updated_at": stamp,
                    "updated_by": updated_by,
                }
            )
            return new, old.cover.get(slot)
        current = self.get(collection_id)
        if current is None:
            raise CollectionNotFoundError()
        if current.status is CollectionStatus.DELETED:
            raise CollectionStateError("Collection is deleted", error_code="COLLECTION_DELETED")
        raise VersionConflictError("Collection changed while the cover was written")

    def get_auto_cover(self, collection_id: str) -> list[str] | None:
        """The stored automatic cover, or ``None`` when the row is gone."""
        collection = self.get(collection_id, consistent=False)
        return list(collection.auto_cover) if collection else None

    def set_auto_cover(self, collection_id: str, refs: list[str]) -> bool:
        """Store the automatic cover (ref keys of the first four items). A derived value: it
        does not bump ``version`` and never changes a row that is gone. Returns whether it wrote."""
        expr = Expression()
        expr.set("auto_cover", refs)
        try:
            self._table.update_item(
                Key=self._core_key(collection_id),
                **expr.params(f"attribute_exists({expr.name('PK')})"),
            )
        except ClientError as error:
            if is_condition_failure(error):
                return False
            raise
        return True

    def soft_delete(self, collection_id: str, *, deleted_by: str) -> Collection:
        """Mark one collection (the root of a subtree) deleted. Only an active one can be."""
        return self._set_status(
            collection_id,
            from_status=CollectionStatus.ACTIVE,
            to_status=CollectionStatus.DELETED,
            actor=deleted_by,
        )

    def recover(self, collection_id: str, *, recovered_by: str) -> Collection:
        """Clear the deleted flag. Only a deleted collection can be recovered."""
        return self._set_status(
            collection_id,
            from_status=CollectionStatus.DELETED,
            to_status=CollectionStatus.ACTIVE,
            actor=recovered_by,
        )

    def hard_delete(self, collection_id: str, *, under_root: str | None = None) -> bool:
        """Delete the core row and its by-grantee rows. Returns ``False`` when the row is gone.

        Without ``under_root`` the collection must be deleted (a purged root): an active one
        raises ``CollectionStateError`` and nothing is removed. With ``under_root`` the
        collection is a descendant of that deleted root, whatever its own status, and the
        transaction also checks that the root is still deleted. Either way the core row goes
        in one transaction guarded by the version just read, so a grant added in between is
        not orphaned. Grantee rows beyond the transaction limit are removed first (an index
        row of a collection that still exists is harmless), so a crash never leaves them
        behind a missing core row.
        """
        for _ in range(_MAX_HARD_DELETE_ATTEMPTS):
            collection = self.get(collection_id)
            if collection is None:
                return False
            if under_root is None and collection.status is not CollectionStatus.DELETED:
                raise CollectionStateError(
                    "Collection is not deleted", error_code="COLLECTION_NOT_DELETED"
                )
            grantee_keys = [
                self._grantee_key(collection_id, g.grantee_id)
                for grants in (collection.grants.users, collection.grants.teams)
                for g in grants.values()
            ]
            guard = 1 if under_root is not None else 0
            split = TRANSACTION_LIMIT - 1 - guard
            first, rest = grantee_keys[:split], grantee_keys[split:]
            if rest:
                self.batch_delete(rest)
            expr = Expression()
            version = expr.name("version")
            condition = f"{version} = {expr.value(collection.version)}"
            if under_root is None:
                condition = f"{expr.name('status')} = {expr.value('deleted')} AND {condition}"
            actions: list[dict[str, Any]] = []
            if under_root is not None:
                check = Expression()
                actions.append(
                    {
                        "ConditionCheck": {
                            "TableName": self.table_name,
                            "Key": self._core_key(under_root),
                            **check.params(
                                f"{check.name('status')} = {check.value('deleted')}",
                                update=False,
                            ),
                        }
                    }
                )
            actions.append(
                {
                    "Delete": {
                        "TableName": self.table_name,
                        "Key": self._core_key(collection_id),
                        **expr.params(condition, update=False),
                    }
                }
            )
            actions.extend({"Delete": {"TableName": self.table_name, "Key": key}} for key in first)
            try:
                self._transact(actions)
            except ClientError as error:
                if is_condition_failure(error):
                    if under_root is not None:
                        root = self.get(under_root)
                        if root is None or root.status is not CollectionStatus.DELETED:
                            raise CollectionStateError(
                                "The root of this subtree is not deleted",
                                error_code="COLLECTION_NOT_DELETED",
                            ) from error
                    continue
                raise
            return True
        raise VersionConflictError("Collection kept changing while it was deleted")
