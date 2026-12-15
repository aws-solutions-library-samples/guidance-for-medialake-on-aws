"""DynamoDB side of a purge — the table operations of :mod:`domain.purge`.

Nothing here scans. A collection's rows are one partition (a query on ``PK``), its children are
one by-parent partition, the favorites that name it are one by-ref partition, and the progress
of a purge is one row under the deleted root's partition (``PURGE#STATE``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from domain import keys
from domain.models import Collection, CollectionStatus, Page, get_current_timestamp
from infra.aux_repositories import FavoriteRepository, RuleRepository
from infra.repositories import PURGE_STARTED_AT, CollectionRepository
from infra.table import (
    MAX_PAGE_SIZE,
    Expression,
    TenantTable,
    is_condition_failure,
)

_PARENT_KEYS = ("PK", "SK", keys.PARENT_PK, keys.PARENT_SK)
_TABLE_KEYS = ("PK", "SK")


class PurgeRepository(TenantTable):
    """The operations a purge needs, for one tenant."""

    def __init__(
        self,
        table_name: str,
        tenant_id: str,
        *,
        dynamodb: Any = None,
        clock: Callable[[], str] = get_current_timestamp,
    ) -> None:
        super().__init__(table_name, tenant_id, dynamodb=dynamodb, clock=clock)
        shared = {"dynamodb": dynamodb, "clock": clock}
        self._collections = CollectionRepository(self.table_name, self.tenant_id, **shared)
        self._rules = RuleRepository(self.table_name, self.tenant_id, **shared)
        self._favorites = FavoriteRepository(self.table_name, self.tenant_id, **shared)

    # --- the collection ---

    def get(self, collection_id: str) -> Collection | None:
        return self._collections.get(collection_id)

    def get_many(self, collection_ids: Sequence[str]) -> dict[str, Collection]:
        return self._collections.get_many(list(collection_ids))

    def claim(self, collection_id: str, *, started_at: str) -> Collection | None:
        """Mark a deleted root as being purged. Idempotent: the first start time is kept.

        Returns ``None`` when the row is gone or is not deleted (it was recovered). The
        recovery of a claimed root is refused, so this is the point after which nothing a
        purge removes can come back.
        """
        expr = Expression()
        started = expr.name(PURGE_STARTED_AT)
        expr.set_expression(f"{started} = if_not_exists({started}, {expr.value(started_at)})")
        condition = (
            f"attribute_exists(PK) AND {expr.name('status')} = "
            f"{expr.value(CollectionStatus.DELETED.value)}"
        )
        try:
            response = self._table.update_item(
                Key=self._core_key(collection_id),
                ReturnValues="ALL_NEW",
                **expr.params(condition),
            )
        except ClientError as error:
            if is_condition_failure(error):
                return None
            raise
        return self._collections._hydrate(response["Attributes"])  # noqa: SLF001

    def stamp_purge_root(self, collection_id: str, root_id: str) -> None:
        """Set ``purge_root_id`` on a descendant's row, so the relay's ``CollectionPurged``
        names the root it was removed with. The row's ``version`` is not touched: this is not
        a change the collection's readers or the index have to see."""
        expr = Expression()
        expr.set("purge_root_id", root_id)
        try:
            self._table.update_item(
                Key=self._core_key(collection_id),
                **expr.params("attribute_exists(PK)"),
            )
        except ClientError as error:
            if not is_condition_failure(error):
                raise

    def hard_delete(self, collection_id: str, *, under_root: str | None = None) -> bool:
        return self._collections.hard_delete(collection_id, under_root=under_root)

    def _core_key(self, collection_id: str) -> dict[str, str]:
        return {"PK": keys.collection_pk(self.tenant_id, collection_id), "SK": keys.CORE_SK}

    # --- the tree ---

    def child_ids(self, parent_id: str, *, limit: int, token: str | None = None) -> Page[str]:
        rows, next_token = self.query_page(
            key_condition=Key(keys.PARENT_PK).eq(keys.parent_key(self.tenant_id, parent_id)),
            key_attrs=_PARENT_KEYS,
            index_name="by-parent",
            limit=limit,
            token=token,
        )
        return Page([keys.collection_id_from_pk(row["PK"]) for row in rows], next_token)

    # --- a collection's rows ---

    def rule_ids(self, collection_id: str, *, limit: int) -> list[str]:
        page = self._rules.list(collection_id, limit=limit)
        return [rule.rule_id for rule in page.items]

    def delete_rule(self, collection_id: str, rule_id: str) -> None:
        self._rules.delete(collection_id, rule_id)

    def other_row_keys(self, collection_id: str, *, limit: int) -> list[dict[str, str]]:
        """First ``limit`` rows of the partition besides the core row and the purge's own progress rows.

        A consistent read from the head of the partition: the caller deletes what it gets, so
        the next call starts past it. A resume token is followed only to get past rows the
        filter rejected (the core row, the progress rows).
        """
        token = None
        while True:
            rows, token = self.query_page(
                key_condition=Key("PK").eq(keys.collection_pk(self.tenant_id, collection_id)),
                key_attrs=_TABLE_KEYS,
                limit=limit,
                token=token,
                consistent=True,
                accept=lambda row: (
                    row["SK"] != keys.CORE_SK and not row["SK"].startswith(keys.PURGE_SK_PREFIX)
                ),
            )
            if rows or token is None:
                return [{"PK": row["PK"], "SK": row["SK"]} for row in rows]

    def delete_rows(self, row_keys: list[dict[str, str]]) -> None:
        prefix = keys.collection_pk(self.tenant_id, "")
        for row in row_keys:
            if not row["PK"].startswith(prefix):
                raise ValueError("row belongs to another tenant")
        self.batch_delete(row_keys)

    def remove_favorites(self, collection_id: str) -> int:
        return self._favorites.remove_all_for(collection_id)

    # --- progress ---

    def _cover_key(self, root_id: str, collection_id: str) -> dict[str, str]:
        return {
            "PK": keys.collection_pk(self.tenant_id, root_id),
            "SK": f"{keys.PURGE_COVER_SK_PREFIX}{collection_id}",
        }

    def keep_cover(self, root_id: str, collection_id: str, cover: Mapping[str, Any]) -> None:
        # An UpdateItem (it creates the row), so the purge needs no PutItem grant.
        expr = Expression()
        expr.set("collection_id", collection_id)
        expr.set("cover", dict(cover))
        expr.set("created_at", self._clock())
        self._table.update_item(Key=self._cover_key(root_id, collection_id), **expr.params())

    def kept_covers(self, root_id: str) -> dict[str, dict[str, Any]]:
        rows, _ = self.query_page(
            key_condition=Key("PK").eq(keys.collection_pk(self.tenant_id, root_id))
            & Key("SK").begins_with(keys.PURGE_COVER_SK_PREFIX),
            key_attrs=_TABLE_KEYS,
            limit=MAX_PAGE_SIZE,
            consistent=True,
        )
        return {row["collection_id"]: dict(row["cover"]) for row in rows}

    def drop_cover(self, root_id: str, collection_id: str) -> None:
        self._table.delete_item(Key=self._cover_key(root_id, collection_id))

    def clear_progress(self, root_id: str) -> None:
        """Delete what is left of the purge's progress rows (none, once every cover is released)."""
        rows, _ = self.query_page(
            key_condition=Key("PK").eq(keys.collection_pk(self.tenant_id, root_id))
            & Key("SK").begins_with(keys.PURGE_SK_PREFIX),
            key_attrs=_TABLE_KEYS,
            limit=MAX_PAGE_SIZE,
            consistent=True,
        )
        self.batch_delete([{"PK": row["PK"], "SK": row["SK"]} for row in rows])
