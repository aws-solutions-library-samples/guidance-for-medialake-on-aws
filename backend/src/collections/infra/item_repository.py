"""Item repository — inclusion transitions as conditional single-row writes.

The transition table is :mod:`domain.item_transitions` (design: Items). Each action reads the row
(strongly consistent), asks the pure function what to write, and writes it with a condition on
``item_version`` (or on the row not existing). When the condition fails another writer got there
first: the row is read again and the action is decided again, so the stored result is the same
whichever order concurrent writers arrive in. No counter is written anywhere.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from domain import item_transitions as transitions
from domain import keys
from domain.errors import ItemWriteConflictError
from domain.item_transitions import ItemDraft, Outcome
from domain.models import Item, ItemLocation, ItemRef, ItemWriteResult, Page
from infra.table import (
    Expression,
    TenantTable,
    from_dynamo,
    is_condition_failure,
    strip_keys,
    to_dynamo,
)

#: Reads and conditional writes tried before giving up on a row that keeps changing.
MAX_WRITE_ATTEMPTS = 10

_TABLE_KEYS = ("PK", "SK")
_REF_KEYS = ("PK", "SK", keys.REF_PK, keys.INDEX_COLLECTION_SK)


class ItemRepository(TenantTable):
    """Item rows (``SK=ITEM#{refKey}`` under the collection's partition)."""

    def _key(self, collection_id: str, ref_key: str) -> dict[str, str]:
        return {
            "PK": keys.collection_pk(self.tenant_id, collection_id),
            "SK": keys.item_sk(ref_key),
        }

    def _row(self, item: Item) -> dict[str, Any]:
        return {
            **self._key(item.collection_id, item.ref_key),
            keys.REF_PK: keys.ref_lookup_key(self.tenant_id, item.ref_key),
            keys.INDEX_COLLECTION_SK: keys.ref_lookup_sort(item.collection_id, item.ref_key),
            **item.model_dump(mode="json", exclude_none=True),
        }

    def _hydrate(self, row: dict[str, Any]) -> Item:
        return Item.model_validate(strip_keys(from_dynamo(row)))

    # --- reads ---

    def get(self, collection_id: str, ref_key: str) -> Item | None:
        row = self._table.get_item(Key=self._key(collection_id, ref_key), ConsistentRead=True).get(
            "Item"
        )
        return self._hydrate(row) if row else None

    def get_many(self, collection_id: str, ref_keys: list[str]) -> dict[str, Item]:
        """Item rows by ref key in one batch (eventually consistent); absent keys are omitted."""
        unique = list(dict.fromkeys(ref_keys))
        rows = self.batch_get([self._key(collection_id, key) for key in unique], consistent=False)
        return {item.ref_key: item for item in (self._hydrate(row) for row in rows)}

    def list(self, collection_id: str, *, limit: int = 100, token: str | None = None) -> Page[Item]:
        """Items in reference-key order, for purges and sweeps. Display order is the items
        index's job (``order_key``), not the table's."""
        rows, next_token = self.query_page(
            key_condition=Key("PK").eq(keys.collection_pk(self.tenant_id, collection_id))
            & Key("SK").begins_with(keys.ITEM_SK_PREFIX),
            key_attrs=_TABLE_KEYS,
            limit=limit,
            token=token,
            consistent=True,
        )
        return Page([self._hydrate(r) for r in rows], next_token)

    def list_by_ref(
        self, ref_key: str, *, exact: bool = False, limit: int = 100, token: str | None = None
    ) -> Page[ItemLocation]:
        """Every item row that points at ``ref_key`` (by-ref index, eventually consistent).

        By default the result is every item of the owning asset: the asset itself and all its
        segments, or the entity. ``exact=True`` keeps only rows for ``ref_key`` itself.
        """
        rows, next_token = self.query_page(
            key_condition=Key(keys.REF_PK).eq(keys.ref_lookup_key(self.tenant_id, ref_key)),
            key_attrs=_REF_KEYS,
            index_name="by-ref",
            limit=limit,
            token=token,
            accept=(lambda row: row["SK"] == keys.item_sk(ref_key)) if exact else None,
        )
        return Page(
            [
                ItemLocation(
                    collection_id=keys.collection_id_from_pk(row["PK"]),
                    ref_key=row["SK"].removeprefix(keys.ITEM_SK_PREFIX),
                )
                for row in rows
            ],
            next_token,
        )

    def present_refs_of_owner(self, collection_id: str, ref_key: str) -> list[str]:
        """Ref keys of the present items of ``collection_id`` that belong to ``ref_key``'s asset.

        One by-ref query for the asset's rows in this collection (the sort key starts with the
        collection id), then a consistent read of each row to see whether it is present. The
        index is eventually consistent, so two adds of one asset racing within the indexer's
        lag can both pass; the rule is enforced on every add, not as a unique constraint.
        """
        found: list[str] = []
        token: str | None = None
        while True:
            rows, token = self.query_page(
                key_condition=Key(keys.REF_PK).eq(keys.ref_lookup_key(self.tenant_id, ref_key))
                & Key(keys.INDEX_COLLECTION_SK).begins_with(f"{collection_id}#"),
                key_attrs=_REF_KEYS,
                index_name="by-ref",
                limit=100,
                token=token,
            )
            for row in rows:
                held_key = row["SK"].removeprefix(keys.ITEM_SK_PREFIX)
                item = self.get(collection_id, held_key)
                if item is not None and item.present:
                    found.append(held_key)
            if token is None:
                return found

    # --- the write loop ---

    def _write(
        self, outcome: Outcome, current: Item | None, collection_id: str, ref_key: str
    ) -> None:
        """Apply ``outcome`` guarded by the state it was decided from. Raises on a lost race."""
        key = self._key(collection_id, ref_key)
        if outcome.write == "delete":
            assert current is not None
            expr = Expression()
            condition = f"{expr.name('item_version')} = {expr.value(current.item_version)}"
            self._table.delete_item(Key=key, **expr.params(condition, update=False))
            return
        assert outcome.item is not None
        if current is None:
            self._table.put_item(
                Item=to_dynamo(self._row(outcome.item)),
                ConditionExpression="attribute_not_exists(PK)",
            )
            return
        item = outcome.item
        expr = Expression()
        expr.set(
            "inclusions",
            {k: v.model_dump(mode="json", exclude_none=True) for k, v in item.inclusions.items()},
        )
        expr.set("excluded", item.excluded)
        expr.set("item_version", item.item_version)
        expr.set("updated_at", item.updated_at)
        expr.set("updated_by", item.updated_by)
        condition = f"{expr.name('item_version')} = {expr.value(current.item_version)}"
        self._table.update_item(Key=key, **expr.params(condition))

    def _apply(
        self, collection_id: str, ref_key: str, decide: Callable[[Item | None], Outcome]
    ) -> ItemWriteResult:
        for _ in range(MAX_WRITE_ATTEMPTS):
            current = self.get(collection_id, ref_key)
            outcome = decide(current)
            if outcome.write != "none":
                try:
                    self._write(outcome, current, collection_id, ref_key)
                except ClientError as error:
                    if is_condition_failure(error):
                        continue
                    raise
            return ItemWriteResult(
                collection_id=collection_id,
                ref_key=ref_key,
                transition=outcome.transition,
                item_version=outcome.item_version,
                item=outcome.item,
                changed=outcome.write != "none",
            )
        raise ItemWriteConflictError()

    def _draft(self, collection_id: str, ref: ItemRef, order_key: str, actor: str) -> ItemDraft:
        return ItemDraft(
            tenant_id=self.tenant_id,
            collection_id=collection_id,
            ref=ref,
            order_key=order_key,
            actor=actor,
            now=self._clock(),
        )

    # --- actions ---

    def add_manual(
        self, collection_id: str, ref: ItemRef, *, order_key: str, actor: str
    ) -> ItemWriteResult:
        """Add by hand. ``order_key`` is used only when the row is created."""
        draft = self._draft(collection_id, ref, order_key, actor)
        return self._apply(
            collection_id, ref.ref_key, lambda cur: transitions.add_manual(cur, draft)
        )

    def remove_manual(self, collection_id: str, ref_key: str, *, actor: str) -> ItemWriteResult:
        """Remove by hand: drops ``manual``; a rule inclusion left means ``excluded``."""
        now = self._clock()
        return self._apply(
            collection_id, ref_key, lambda cur: transitions.remove_manual(cur, actor=actor, now=now)
        )

    #: Excluding a rule-fed item and removing it by hand are one transition.
    exclude = remove_manual

    def restore(self, collection_id: str, ref_key: str, *, actor: str) -> ItemWriteResult:
        now = self._clock()
        return self._apply(
            collection_id, ref_key, lambda cur: transitions.restore(cur, actor=actor, now=now)
        )

    def rule_hit(
        self,
        collection_id: str,
        ref: ItemRef,
        *,
        rule_id: str,
        rule_version: int,
        seq: int,
        order_key: str,
        actor: str,
    ) -> ItemWriteResult:
        draft = self._draft(collection_id, ref, order_key, actor)
        return self._apply(
            collection_id,
            ref.ref_key,
            lambda cur: transitions.rule_hit(
                cur, draft, rule_id=rule_id, rule_version=rule_version, seq=seq
            ),
        )

    def rule_miss(
        self, collection_id: str, ref_key: str, *, rule_id: str, seq: int, actor: str
    ) -> ItemWriteResult:
        now = self._clock()
        return self._apply(
            collection_id,
            ref_key,
            lambda cur: transitions.rule_miss(cur, rule_id=rule_id, seq=seq, actor=actor, now=now),
        )

    def rule_sweep(
        self,
        collection_id: str,
        ref_key: str,
        *,
        rule_id: str,
        below_rule_version: int,
        actor: str,
    ) -> ItemWriteResult:
        """Drop ``rule:{id}`` if it was written for a rule version older than ``below_rule_version``."""
        now = self._clock()
        return self._apply(
            collection_id,
            ref_key,
            lambda cur: transitions.rule_sweep(
                cur, rule_id=rule_id, below_rule_version=below_rule_version, actor=actor, now=now
            ),
        )

    def rule_release(
        self, collection_id: str, ref_key: str, *, rule_id: str, keep: bool, actor: str
    ) -> ItemWriteResult:
        """A deleted rule lets go of the item: ``keep`` makes it manual, otherwise the row may go."""
        now = self._clock()
        return self._apply(
            collection_id,
            ref_key,
            lambda cur: transitions.rule_release(
                cur, rule_id=rule_id, keep=keep, actor=actor, now=now
            ),
        )

    def purge(self, collection_id: str, ref_key: str) -> ItemWriteResult:
        """Delete the row whatever it holds (its asset or entity was deleted)."""
        return self._apply(collection_id, ref_key, transitions.purge)

    def merge_item(
        self, collection_id: str, from_ref_key: str, to_ref: ItemRef, *, actor: str
    ) -> bool:
        """Move the item of ``from_ref_key`` to ``to_ref`` (an entity was merged into another).

        The survivor's row is written first (the union of both rows, or a copy of the old row at
        the new key) and the old row is deleted second, each guarded by the version it was read
        at, so a crash between them leaves both rows and a replay finishes the job, and the item
        is never absent in between. Returns ``False`` when the old row is gone (a replay).
        """
        if from_ref_key == to_ref.ref_key:
            return False
        for _ in range(MAX_WRITE_ATTEMPTS):
            source = self.get(collection_id, from_ref_key)
            if source is None:
                return False
            target = self.get(collection_id, to_ref.ref_key)
            now = self._clock()
            merged = transitions.merge_items(source, target, ref=to_ref, actor=actor, now=now)
            try:
                if merged.write != "none":
                    self._write(merged, target, collection_id, to_ref.ref_key)
                self._write(transitions.purge(source), source, collection_id, from_ref_key)
            except ClientError as error:
                if is_condition_failure(error):
                    continue
                raise
            return True
        raise ItemWriteConflictError()

    def set_order_key(
        self, collection_id: str, ref_key: str, order_key: str, *, actor: str
    ) -> int | None:
        """Move an item: one ``order_key`` write that does not change presence.

        Returns the new ``item_version``, or ``None`` when there is no such row. Concurrent
        reorders of one item are last-writer-wins; reorders of different items never touch
        each other's rows.
        """
        expr = Expression()
        expr.set("order_key", order_key)
        version = expr.name("item_version")
        expr.set_expression(f"{version} = {version} + {expr.value(1)}")
        expr.set("updated_at", self._clock())
        expr.set("updated_by", actor)
        try:
            response = self._table.update_item(
                Key=self._key(collection_id, ref_key),
                ReturnValues="UPDATED_NEW",
                **expr.params("attribute_exists(PK)"),
            )
        except ClientError as error:
            if is_condition_failure(error):
                return None
            raise
        return int(from_dynamo(response["Attributes"])["item_version"])
