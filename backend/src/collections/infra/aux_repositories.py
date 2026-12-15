"""Favorite, type and rule repositories (see :mod:`infra.repositories` for the core rows)."""

from __future__ import annotations

from typing import Any

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from domain import keys
from domain.errors import (
    CollectionNotFoundError,
    CollectionTypeConflictError,
    CollectionTypeNotFoundError,
    RuleConflictError,
    RuleLimitExceededError,
    RuleNotFoundError,
    VersionConflictError,
)
from domain.models import MAX_RULES_PER_COLLECTION, CollectionType, Favorite, Page, Rule, RuleState
from infra.table import (
    Expression,
    TenantTable,
    from_dynamo,
    is_condition_failure,
    strip_keys,
    to_dynamo,
)

_TABLE_KEYS = ("PK", "SK")
_PARENT_KEYS = ("PK", "SK", keys.PARENT_PK, keys.PARENT_SK)


class FavoriteRepository(TenantTable):
    """One row per favorite, under the user's partition. No cap."""

    def _key(self, user_id: str, collection_id: str) -> dict[str, str]:
        return {
            "PK": keys.user_pk(self.tenant_id, user_id),
            "SK": keys.favorite_sk(collection_id),
        }

    def add(self, user_id: str, collection_id: str) -> Favorite:
        """Favorite a collection. Idempotent: the first ``created_at`` is kept."""
        expr = Expression()
        created = expr.name("created_at")
        expr.set_expression(f"{created} = if_not_exists({created}, {expr.value(self._clock())})")
        expr.set("tenant_id", self.tenant_id)
        expr.set("user_id", user_id)
        expr.set("collection_id", collection_id)
        # Opt into the by-ref index, so a purge finds every user's favorite of the collection.
        expr.set(keys.REF_PK, keys.favorite_lookup_key(self.tenant_id, collection_id))
        expr.set(keys.INDEX_COLLECTION_SK, user_id)
        # The tenant-wide favorites partition of by-parent (see ``keys.FAVORITE_LIST_PARTITION``).
        expr.set(keys.PARENT_PK, keys.favorite_list_key(self.tenant_id))
        expr.set(keys.PARENT_SK, f"{user_id}#{collection_id}")
        response = self._table.update_item(
            Key=self._key(user_id, collection_id), ReturnValues="ALL_NEW", **expr.params()
        )
        return Favorite.model_validate(strip_keys(from_dynamo(response["Attributes"])))

    def remove(self, user_id: str, collection_id: str) -> None:
        self._table.delete_item(Key=self._key(user_id, collection_id))

    def user_ids_for(
        self, collection_id: str, *, limit: int = 100, token: str | None = None
    ) -> Page[str]:
        """Ids of the users who favorited ``collection_id`` (by-ref index, a query, no scan)."""
        rows, next_token = self.query_page(
            key_condition=Key(keys.REF_PK).eq(
                keys.favorite_lookup_key(self.tenant_id, collection_id)
            ),
            key_attrs=("PK", "SK", keys.REF_PK, keys.INDEX_COLLECTION_SK),
            index_name="by-ref",
            limit=limit,
            token=token,
        )
        return Page([row[keys.INDEX_COLLECTION_SK] for row in rows], next_token)

    def remove_all_for(self, collection_id: str, *, batch: int = 100) -> int:
        """Delete every user's favorite of ``collection_id``. Returns how many were removed.

        Pages the by-ref partition with a resume token (the index is eventually consistent, so it
        never re-reads from the head). A crash resumes by running it again: rows already
        deleted are no longer in the index.
        """
        removed = 0
        token = None
        while True:
            page = self.user_ids_for(collection_id, limit=batch, token=token)
            if page.items:
                self.batch_delete([self._key(user, collection_id) for user in page.items])
                removed += len(page.items)
            token = page.next_token
            if token is None:
                return removed

    def delete_all(self, user_id: str) -> int:
        """Delete every favorite of ``user_id`` (the user left the tenant). Returns how many."""
        deleted, token = 0, None
        while True:
            rows, token = self.query_page(
                key_condition=Key("PK").eq(keys.user_pk(self.tenant_id, user_id))
                & Key("SK").begins_with(keys.FAVORITE_SK_PREFIX),
                key_attrs=_TABLE_KEYS,
                limit=100,
                token=token,
                consistent=True,
            )
            self.batch_delete([{"PK": r["PK"], "SK": r["SK"]} for r in rows])
            deleted += len(rows)
            if token is None:
                return deleted

    def among(self, user_id: str, collection_ids: list[str]) -> set[str]:
        """Which of ``collection_ids`` the user has favorited (decorates a list page)."""
        rows = self.batch_get(
            [self._key(user_id, c) for c in dict.fromkeys(collection_ids)], consistent=False
        )
        return {row["collection_id"] for row in rows}

    def list(self, user_id: str, *, limit: int = 100, token: str | None = None) -> Page[Favorite]:
        rows, next_token = self.query_page(
            key_condition=Key("PK").eq(keys.user_pk(self.tenant_id, user_id))
            & Key("SK").begins_with(keys.FAVORITE_SK_PREFIX),
            key_attrs=_TABLE_KEYS,
            limit=limit,
            token=token,
        )
        return Page([Favorite.model_validate(strip_keys(r)) for r in rows], next_token)


_TYPE_UPDATABLE = frozenset(
    {
        "name",
        "description",
        "icon",
        "color",
        "allowed_item_kinds",
        "allowed_media_types",
        "no_duplicate_assets",
        "versioned",
        "block",
        "actions",
    }
)


class TypeRepository(TenantTable):
    """Collection types. They list through the by-parent index (no scan, no extra index)."""

    def _key(self, type_id: str) -> dict[str, str]:
        return {"PK": keys.type_pk(self.tenant_id, type_id), "SK": keys.CORE_SK}

    def _row(self, collection_type: CollectionType) -> dict[str, Any]:
        return {
            **self._key(collection_type.type_id),
            keys.PARENT_PK: keys.type_list_key(self.tenant_id),
            keys.PARENT_SK: keys.name_key(collection_type.name, collection_type.type_id),
            **collection_type.model_dump(mode="json", exclude_none=True),
        }

    def _hydrate(self, row: dict[str, Any]) -> CollectionType:
        return CollectionType.model_validate(strip_keys(from_dynamo(row)))

    def _put(self, collection_type: CollectionType) -> CollectionType | None:
        if collection_type.tenant_id != self.tenant_id:
            raise ValueError("type belongs to another tenant")
        stored = collection_type.model_copy(update={"version": 1})
        try:
            self._table.put_item(
                Item=to_dynamo(self._row(stored)), ConditionExpression="attribute_not_exists(PK)"
            )
        except ClientError as error:
            if is_condition_failure(error):
                return None
            raise
        return stored

    def create(self, collection_type: CollectionType) -> CollectionType:
        """Raises ``CollectionTypeConflictError`` when the id is taken."""
        stored = self._put(collection_type)
        if stored is None:
            raise CollectionTypeConflictError()
        return stored

    def seed(self, collection_type: CollectionType) -> bool:
        """Create the type unless it exists (a conditional put). Returns whether it was created."""
        return self._put(collection_type) is not None

    def get(self, type_id: str) -> CollectionType | None:
        row = self._table.get_item(Key=self._key(type_id), ConsistentRead=True).get("Item")
        return self._hydrate(row) if row else None

    def require(self, type_id: str) -> CollectionType:
        found = self.get(type_id)
        if found is None:
            raise CollectionTypeNotFoundError()
        return found

    def update(
        self, type_id: str, *, expected_version: int, changes: dict[str, Any], updated_by: str
    ) -> CollectionType:
        """Change fields of a type if its ``version`` is still ``expected_version``."""
        unknown = set(changes) - _TYPE_UPDATABLE
        if unknown:
            raise ValueError(f"not updatable: {sorted(unknown)}")
        expr = Expression()
        for attribute, value in changes.items():
            if value is None:
                expr.remove(attribute)
            else:
                expr.set(attribute, value)
        if changes.get("name") is not None:
            expr.set(keys.PARENT_SK, keys.name_key(changes["name"], type_id))
        version = expr.name("version")
        expr.set_expression(f"{version} = {version} + {expr.value(1)}")
        expr.set("updated_at", self._clock())
        expr.set("updated_by", updated_by)
        condition = f"attribute_exists(PK) AND {version} = {expr.value(expected_version)}"
        try:
            response = self._table.update_item(
                Key=self._key(type_id), ReturnValues="ALL_NEW", **expr.params(condition)
            )
        except ClientError as error:
            if not is_condition_failure(error):
                raise
            if self.get(type_id) is None:
                raise CollectionTypeNotFoundError() from error
            raise VersionConflictError("Collection type was modified by another request") from error
        return self._hydrate(response["Attributes"])

    def delete(self, type_id: str, *, expected_version: int | None = None) -> bool:
        """Delete a type. Returns ``False`` if it was not there. The in-use check is the caller's."""
        kwargs: dict[str, Any] = {}
        if expected_version is not None:
            kwargs = {
                "ConditionExpression": "#v = :v",
                "ExpressionAttributeNames": {"#v": "version"},
                "ExpressionAttributeValues": {":v": expected_version},
            }
        try:
            response = self._table.delete_item(
                Key=self._key(type_id), ReturnValues="ALL_OLD", **kwargs
            )
        except ClientError as error:
            if not is_condition_failure(error):
                raise
            if self.get(type_id) is None:
                return False
            raise VersionConflictError("Collection type was modified by another request") from error
        return bool(response.get("Attributes"))

    def list(self, *, limit: int = 100, token: str | None = None) -> Page[CollectionType]:
        rows, next_token = self.query_page(
            key_condition=Key(keys.PARENT_PK).eq(keys.type_list_key(self.tenant_id)),
            key_attrs=_PARENT_KEYS,
            index_name="by-parent",
            limit=limit,
            token=token,
        )
        return Page([self._hydrate(r) for r in rows], next_token)


#: Attributes ``RuleRepository.set_state`` may write besides the state.
_SETTABLE = frozenset(
    {
        "saved_match_id",
        "backfill_id",
        "last_backfill",
        "error",
        "failure_reason",
        "failed_fields",
        "delete_items",
        "checkpoint",
    }
)


class RuleRepository(TenantTable):
    """Rule rows. ``rule_version`` guards every rewrite; state changes name the version they act on."""

    def _key(self, collection_id: str, rule_id: str) -> dict[str, str]:
        return {
            "PK": keys.collection_pk(self.tenant_id, collection_id),
            "SK": keys.rule_sk(rule_id),
        }

    def _hydrate(self, row: dict[str, Any]) -> Rule:
        return Rule.model_validate(strip_keys(from_dynamo(row)))

    def _core_key(self, collection_id: str) -> dict[str, str]:
        return {"PK": keys.collection_pk(self.tenant_id, collection_id), "SK": keys.CORE_SK}

    def create(self, rule: Rule) -> Rule:
        """Write a new rule at ``rule_version`` 1 in state ``pending``.

        The rule row and the collection's ``rule_count`` change in one transaction. The counter
        is incremented only below ``MAX_RULES_PER_COLLECTION``, so two concurrent creates cannot
        both take the last place. The counter does not bump the collection's ``version``.

        Raises:
            RuleConflictError: a rule with this id exists.
            RuleLimitExceededError: the collection already holds the maximum.
            CollectionNotFoundError: no such collection.
        """
        if rule.tenant_id != self.tenant_id:
            raise ValueError("rule belongs to another tenant")
        stored = rule.model_copy(update={"rule_version": 1, "state": RuleState.PENDING})
        row = {
            **self._key(rule.collection_id, rule.rule_id),
            **stored.model_dump(mode="json", exclude_none=True),
        }
        counter = Expression()
        count = counter.name("rule_count")
        counter.set_expression(
            f"{count} = if_not_exists({count}, {counter.value(0)}) + {counter.value(1)}"
        )
        condition = (
            f"attribute_exists({counter.name('PK')}) AND "
            f"(attribute_not_exists({count}) OR {count} < {counter.value(MAX_RULES_PER_COLLECTION)})"
        )
        try:
            self._client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self.table_name,
                            "Item": to_dynamo(row),
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    },
                    {
                        "Update": {
                            "TableName": self.table_name,
                            "Key": self._core_key(rule.collection_id),
                            **counter.params(condition),
                        }
                    },
                ]
            )
        except ClientError as error:
            if not is_condition_failure(error):
                raise
            reasons = error.response.get("CancellationReasons") or []
            if reasons and (reasons[0] or {}).get("Code") == "ConditionalCheckFailed":
                raise RuleConflictError() from error
            core = self._table.get_item(Key=self._core_key(rule.collection_id)).get("Item")
            if core is None:
                raise CollectionNotFoundError() from error
            raise RuleLimitExceededError() from error
        return stored

    def get(self, collection_id: str, rule_id: str) -> Rule | None:
        row = self._table.get_item(Key=self._key(collection_id, rule_id), ConsistentRead=True).get(
            "Item"
        )
        return self._hydrate(row) if row else None

    def list(self, collection_id: str, *, limit: int = 100, token: str | None = None) -> Page[Rule]:
        rows, next_token = self.query_page(
            key_condition=Key("PK").eq(keys.collection_pk(self.tenant_id, collection_id))
            & Key("SK").begins_with(keys.RULE_SK_PREFIX),
            key_attrs=_TABLE_KEYS,
            limit=limit,
            token=token,
            consistent=True,
        )
        return Page([self._hydrate(r) for r in rows], next_token)

    def _write(
        self,
        collection_id: str,
        rule_id: str,
        expr: Expression,
        expected: int,
        not_states: tuple[RuleState, ...] = (),
    ) -> Rule:
        expr.set("updated_at", self._clock())
        condition = f"attribute_exists(PK) AND {expr.name('rule_version')} = {expr.value(expected)}"
        for excluded in not_states:
            condition += f" AND {expr.name('state')} <> {expr.value(excluded.value)}"
        try:
            response = self._table.update_item(
                Key=self._key(collection_id, rule_id),
                ReturnValues="ALL_NEW",
                **expr.params(condition),
            )
        except ClientError as error:
            if not is_condition_failure(error):
                raise
            if self.get(collection_id, rule_id) is None:
                raise RuleNotFoundError() from error
            raise VersionConflictError("Rule was modified by another request") from error
        return self._hydrate(response["Attributes"])

    def update(
        self,
        collection_id: str,
        rule_id: str,
        *,
        expected_rule_version: int,
        updated_by: str,
        name: str | None = None,
        document: dict[str, Any] | None = None,
    ) -> Rule:
        """Change the name or the document.

        A new document bumps ``rule_version``, resets the state to ``pending`` and clears the
        error: every inclusion written for the old version is suspect until a backfill for the
        new one completes.
        """
        expr = Expression()
        if name is not None:
            expr.set("name", name)
        if document is not None:
            expr.set("document", document)
            version = expr.name("rule_version")
            expr.set_expression(f"{version} = {version} + {expr.value(1)}")
            expr.set("state", RuleState.PENDING.value)
            expr.remove("error")
            # The backfill of the old document is no longer this rule's; the registration of
            # the new one names its own once Search answers.
            expr.remove("backfill_id")
            expr.remove("checkpoint")
        expr.set("updated_by", updated_by)
        return self._write(
            collection_id, rule_id, expr, expected_rule_version, (RuleState.DELETING,)
        )

    def set_state(
        self,
        collection_id: str,
        rule_id: str,
        state: RuleState,
        *,
        expected_rule_version: int,
        updated_by: str,
        not_states: tuple[RuleState, ...] = (),
        **fields: Any,
    ) -> Rule:
        """Move a rule to ``state``, only if it is still at ``expected_rule_version``.

        A stale backfill completion therefore cannot overwrite the state of a newer rule
        version. ``fields`` may name ``saved_match_id``, ``backfill_id``, ``last_backfill``, ``error``,
        ``delete_items`` and ``checkpoint``; ``None`` removes the attribute. Only the named
        attributes are written. ``not_states`` names states the row must not be in: a write that
        finds one is refused as a version conflict, so a job in flight cannot undo a delete.
        """
        unknown = set(fields) - _SETTABLE
        if unknown:
            raise ValueError(f"not settable: {sorted(unknown)}")
        expr = Expression()
        expr.set("state", state.value)
        for attribute, value in fields.items():
            if value is None:
                expr.remove(attribute)
            else:
                expr.set(attribute, value)
        expr.set("updated_by", updated_by)
        return self._write(collection_id, rule_id, expr, expected_rule_version, not_states)

    def save_progress(
        self,
        collection_id: str,
        rule_id: str,
        *,
        expected_rule_version: int,
        updated_by: str,
        not_states: tuple[RuleState, ...] = (RuleState.DELETING,),
        **fields: Any,
    ) -> Rule:
        """Write ``checkpoint`` and ``last_backfill`` without touching the state or its event.

        ``None`` removes an attribute. Refused as a version conflict when the version moved or
        the row is in one of ``not_states`` (by default: being deleted).
        """
        unknown = set(fields) - {"checkpoint", "last_backfill"}
        if unknown:
            raise ValueError(f"not progress fields: {sorted(unknown)}")
        expr = Expression()
        for attribute, value in fields.items():
            if value is None:
                expr.remove(attribute)
            else:
                expr.set(attribute, value)
        expr.set("updated_by", updated_by)
        return self._write(collection_id, rule_id, expr, expected_rule_version, not_states)

    def delete(
        self, collection_id: str, rule_id: str, *, expected_rule_version: int | None = None
    ) -> bool:
        """Delete a rule row and release its place in ``rule_count``. ``False`` if it was not there.

        With the collection row present the two writes are one transaction. A collection row
        that is already gone (a purge) has no counter left, so the rule row alone is deleted.
        """
        rule_condition = "attribute_exists(PK)"
        names: dict[str, str] = {}
        values: dict[str, Any] = {}
        if expected_rule_version is not None:
            rule_condition += " AND #v = :v"
            names["#v"] = "rule_version"
            values[":v"] = expected_rule_version
        delete: dict[str, Any] = {
            "TableName": self.table_name,
            "Key": self._key(collection_id, rule_id),
            "ConditionExpression": rule_condition,
        }
        if names:
            delete["ExpressionAttributeNames"] = names
            delete["ExpressionAttributeValues"] = values
        counter = Expression()
        count = counter.name("rule_count")
        counter.set_expression(f"{count} = {count} - {counter.value(1)}")
        condition = f"attribute_exists({counter.name('PK')}) AND {count} > {counter.value(0)}"
        try:
            self._client.transact_write_items(
                TransactItems=[
                    {"Delete": delete},
                    {
                        "Update": {
                            "TableName": self.table_name,
                            "Key": self._core_key(collection_id),
                            **counter.params(condition),
                        }
                    },
                ]
            )
            return True
        except ClientError as error:
            if not is_condition_failure(error):
                raise
            reasons = error.response.get("CancellationReasons") or []
            rule_failed = (
                bool(reasons) and (reasons[0] or {}).get("Code") == "ConditionalCheckFailed"
            )
            if rule_failed:
                if self.get(collection_id, rule_id) is None:
                    return False
                raise VersionConflictError("Rule was modified by another request") from error
        # The rule row is fine but the counter cannot be lowered (no collection row, or a count
        # of zero left by a row written before the counter existed): remove the rule alone.
        return self._delete_row_only(collection_id, rule_id, expected_rule_version)

    def _delete_row_only(
        self, collection_id: str, rule_id: str, expected_rule_version: int | None
    ) -> bool:
        kwargs: dict[str, Any] = {}
        if expected_rule_version is not None:
            kwargs = {
                "ConditionExpression": "#v = :v",
                "ExpressionAttributeNames": {"#v": "rule_version"},
                "ExpressionAttributeValues": {":v": expected_rule_version},
            }
        try:
            response = self._table.delete_item(
                Key=self._key(collection_id, rule_id), ReturnValues="ALL_OLD", **kwargs
            )
        except ClientError as error:
            if not is_condition_failure(error):
                raise
            if self.get(collection_id, rule_id) is None:
                return False
            raise VersionConflictError("Rule was modified by another request") from error
        return bool(response.get("Attributes"))
