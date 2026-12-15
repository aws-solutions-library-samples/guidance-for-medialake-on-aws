"""Stream records built from rows the real repositories wrote, and a fake OpenSearch.

The indexer, the reindex tool and the path rewrite worker all read rows the repositories store
(snake_case, with the table and index keys). Building the rows by hand let the indexer read the
wrong attribute names and still pass, so every record here comes from a repository write read back
through DynamoDB (moto): ``World`` writes and ``World.record`` reads the row before and after.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable
from typing import Any

from boto3.dynamodb.types import TypeSerializer
from domain import keys
from domain.models import Collection, ItemKind, ItemRef, Owner, OwnerKind
from infra.item_repository import ItemRepository
from infra.repositories import CollectionRepository

from .support import TABLE_NAME, TENANT

COLL = "collections-v2-test"
ITEMS = "collection-items-test"

_SERIALIZER = TypeSerializer()
_sequence = itertools.count(1)
USER = Owner(kind=OwnerKind.USER, id="u-owner")


def image(row: dict[str, Any]) -> dict[str, Any]:
    """A row as the stream shows it: DynamoDB-typed attributes."""
    return {k: _SERIALIZER.serialize(v) for k, v in row.items()}


def record(
    new: dict[str, Any] | None = None,
    old: dict[str, Any] | None = None,
    *,
    name: str | None = None,
    created: float | None = None,
) -> dict[str, Any]:
    """A stream record. ``new`` only is an INSERT, ``old`` only a REMOVE, both a MODIFY."""
    name = name or ("REMOVE" if new is None else "MODIFY" if old else "INSERT")
    row = new or old
    assert row is not None
    body: dict[str, Any] = {
        "SequenceNumber": f"{next(_sequence):020d}",
        "Keys": {"PK": {"S": row["PK"]}, "SK": {"S": row["SK"]}},
    }
    if new is not None:
        body["NewImage"] = image(new)
    if old is not None:
        body["OldImage"] = image(old)
    if created is not None:
        body["ApproximateCreationDateTime"] = created
    return {"eventName": name, "dynamodb": body}


def seq(rec: dict[str, Any]) -> str:
    return rec["dynamodb"]["SequenceNumber"]


def asset(asset_id: str = "a1") -> ItemRef:
    return ItemRef(
        kind=ItemKind.ASSET,
        ref_key=f"ASSET#{asset_id}",
        ref={"kind": "asset", "assetId": asset_id},
    )


def segment(asset_id: str = "a1", start: int = 0, end: int = 5) -> ItemRef:
    return ItemRef(
        kind=ItemKind.ASSET_SEGMENT,
        ref_key=f"ASEG#{asset_id}#T#{start:016d}#{end:016d}",
        ref={"kind": "asset_segment", "assetId": asset_id},
    )


def entity(entity_id: str = "e1") -> ItemRef:
    return ItemRef(
        kind=ItemKind.ENTITY,
        ref_key=f"ENTITY#{entity_id}",
        ref={"kind": "entity", "entityId": entity_id},
    )


class World:
    """The real repositories of one tenant over moto, and the raw rows they leave."""

    def __init__(self, dynamodb: Any, clock: Callable[[], str], tenant: str = TENANT) -> None:
        self.tenant = tenant
        self.table = dynamodb.Table(TABLE_NAME)
        self.collections = CollectionRepository(TABLE_NAME, tenant, dynamodb=dynamodb, clock=clock)
        self.items = ItemRepository(TABLE_NAME, tenant, dynamodb=dynamodb, clock=clock)

    # --- raw rows, as the stream shows them ---

    def core_row(self, collection_id: str) -> dict[str, Any] | None:
        key = {"PK": keys.collection_pk(self.tenant, collection_id), "SK": keys.CORE_SK}
        return self.table.get_item(Key=key, ConsistentRead=True).get("Item")

    def item_row(self, collection_id: str, ref_key: str) -> dict[str, Any] | None:
        key = {
            "PK": keys.collection_pk(self.tenant, collection_id),
            "SK": keys.item_sk(ref_key),
        }
        return self.table.get_item(Key=key, ConsistentRead=True).get("Item")

    # --- writes that return the record the stream would carry ---

    def create(
        self,
        collection_id: str,
        *,
        parent: str | None = None,
        name: str | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        """Create a collection under ``parent`` (path taken from the parent's row)."""
        path: list[str] = []
        if parent is not None:
            parent_core = self.collections.require(parent)
            path = [*parent_core.path, parent]
        self.collections.create(
            Collection(
                tenant_id=self.tenant,
                collection_id=collection_id,
                name=name or f"Name {collection_id}",
                owner=USER,
                parent_id=parent,
                path=path,
                created_by="u-owner",
                updated_by="u-owner",
                **extra,
            )
        )
        return record(self.core_row(collection_id))

    def change(self, collection_id: str, write: Callable[[], Any]) -> dict[str, Any]:
        """Run a core-row ``write`` and return the MODIFY record of the row it changed."""
        old = self.core_row(collection_id)
        write()
        return record(self.core_row(collection_id), old)

    def rename(self, collection_id: str, name: str) -> dict[str, Any]:
        current = self.collections.require(collection_id)
        return self.change(
            collection_id,
            lambda: self.collections.update(
                collection_id,
                expected_version=current.version,
                changes={"name": name},
                updated_by="u2",
            ),
        )

    def move(self, collection_id: str, parent: str | None) -> dict[str, Any]:
        """Re-parent a collection the way the service does (new path from the new parent's row)."""
        current = self.collections.require(collection_id)
        path = [] if parent is None else [*self.collections.require(parent).path, parent]
        return self.change(
            collection_id,
            lambda: self.collections.move(
                collection_id,
                expected_version=current.version,
                parent_id=parent,
                path=path,
                updated_by="u2",
            ),
        )

    def add_item(self, collection_id: str, ref: ItemRef, order_key: str = "m") -> dict[str, Any]:
        self.items.add_manual(collection_id, ref, order_key=order_key, actor="u1")
        return record(self.item_row(collection_id, ref.ref_key))

    def reorder(self, collection_id: str, ref_key: str, order_key: str) -> dict[str, Any]:
        old = self.item_row(collection_id, ref_key)
        self.items.set_order_key(collection_id, ref_key, order_key, actor="u1")
        return record(self.item_row(collection_id, ref_key), old)

    def remove_row(self, collection_id: str, ref_key: str | None = None) -> dict[str, Any]:
        """Delete a row for real and return its REMOVE record."""
        old = (
            self.core_row(collection_id)
            if ref_key is None
            else self.item_row(collection_id, ref_key)
        )
        assert old is not None
        self.table.delete_item(Key={"PK": old["PK"], "SK": old["SK"]})
        return record(None, old)


class _NotFound(Exception):
    status_code = 404


class FakeOpenSearch:
    """Just enough of the client: bulk, get, update_by_query, search."""

    def __init__(self) -> None:
        self.docs: dict[tuple[str, str], dict[str, Any]] = {}
        self.versions: dict[tuple[str, str], int] = {}
        self.routings: list[str] = []
        self.fail_ids: dict[str, int] = {}
        self.fail_bulk = False
        self.fail_update_by_query = False
        self.fail_search = False
        self.search_calls: list[dict[str, Any]] = []
        self.update_calls: list[dict[str, Any]] = []
        self.bulk_calls = 0

    def bulk(self, body: list[dict[str, Any]], refresh: bool = False) -> dict[str, Any]:
        self.bulk_calls += 1
        if self.fail_bulk:
            raise ConnectionError("down")
        items: list[dict[str, Any]] = []
        i = 0
        while i < len(body):
            ((action, meta),) = body[i].items()
            i += 1
            source = None
            if action == "index":
                source = body[i]
                i += 1
            assert meta["version_type"] == "external"
            self.routings.append(meta["routing"])
            key = (meta["_index"], meta["_id"])
            status = 200
            if meta["_id"] in self.fail_ids:
                status = self.fail_ids[meta["_id"]]
            elif key in self.versions and meta["version"] <= self.versions[key]:
                status = 409
            elif action == "delete" and key not in self.docs:
                status = 404
                self.versions[key] = meta["version"]
            elif action == "index":
                self.docs[key] = source
                self.versions[key] = meta["version"]
            else:
                del self.docs[key]
                self.versions[key] = meta["version"]
            items.append(
                {action: {"status": status, "error": {"type": "x"} if status >= 400 else None}}
            )
        return {
            "errors": any(next(iter(i.values()))["status"] >= 300 for i in items),
            "items": items,
        }

    def get(self, index: str, id: str, routing: str, _source_includes: list[str]) -> dict[str, Any]:
        doc = self.docs.get((index, id))
        if doc is None:
            raise _NotFound()
        return {"_source": {k: doc[k] for k in _source_includes if k in doc}}

    def update_by_query(
        self, index: str, body: dict[str, Any], routing: str, **kwargs: Any
    ) -> dict[str, Any]:
        self.update_calls.append({"index": index, "body": body, "routing": routing, **kwargs})
        if self.fail_update_by_query:
            return {"failures": [{"cause": "x"}], "timed_out": False}
        terms = {
            next(iter(f["term"])): next(iter(f["term"].values()))
            for f in body["query"]["bool"]["filter"]
        }
        for (idx, _), doc in self.docs.items():
            if idx == index and all(doc.get(k) == v for k, v in terms.items()):
                doc["path"] = body["script"]["params"]["path"]
        return {"failures": [], "timed_out": False}

    def search(
        self, index: str, body: dict[str, Any], routing: str | None = None
    ) -> dict[str, Any]:
        """Term filters, one ascending sort on a keyword field, ``search_after`` and ``size``."""
        self.search_calls.append({"index": index, "body": body, "routing": routing})
        if self.fail_search:
            raise ConnectionError("search down")
        terms = [next(iter(f["term"].items())) for f in body["query"]["bool"]["filter"]]

        def matches(doc: dict[str, Any]) -> bool:
            for field, value in terms:
                held = doc.get(field)
                if not (value in held if isinstance(held, list) else held == value):
                    return False
            return True

        (sort_field,) = (next(iter(s)) for s in body["sort"])
        hits = sorted(
            (doc for (idx, _), doc in self.docs.items() if idx == index and matches(doc)),
            key=lambda doc: doc[sort_field],
        )
        after = body.get("search_after")
        if after:
            hits = [doc for doc in hits if doc[sort_field] > after[0]]
        hits = hits[: body["size"]]
        return {
            "hits": {
                "hits": [
                    {
                        "_source": {k: v for k, v in doc.items() if k in body.get("_source", [])},
                        "sort": [doc[sort_field]],
                    }
                    for doc in hits
                ]
            }
        }

    # helpers
    def core(self, tenant: str, cid: str) -> dict[str, Any] | None:
        return self.docs.get((COLL, f"{tenant}#{cid}"))

    def item(self, tenant: str, cid: str, ref: str) -> dict[str, Any] | None:
        return self.docs.get((ITEMS, f"{tenant}#{cid}#{ref}"))
