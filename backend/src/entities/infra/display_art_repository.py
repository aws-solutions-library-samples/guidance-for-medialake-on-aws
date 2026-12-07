"""Presentation-art provenance rows (``ART#{slot}`` in the entity partition).

One row per (entity, art slot), in the entity's own tenant partition. The row is
the answer to everything the S3 key cannot express:

* **which object is current** — so a replacement knows what to supersede;
* **who chose it** — ``origin`` is ``"human"`` or ``"pipeline"``, which is what
  lets an automated producer fill an empty slot without ever overwriting a
  curator's choice;
* **the licence and attribution** — for externally sourced art, the credit the UI
  is obliged to display. Storing this next to the entity rather than in the object
  metadata means the art detail page can render a credit line without an S3 read
  per card.

Why the owner's partition: the entity's delete, erase and merge paths already walk
this partition. A row here is found by code that already exists; a row in some
central art table would need every owning domain to publish an event and the media
domain to subscribe to it, for the same effect and three more moving parts.

"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key
from domain.activity import ActivityContext
from infra.entity_writes import CONTROL, EntityWrite, marshal, transact

from shared_utilities import entity_keys as ek

#: Set when a human explicitly chose this art. A pipeline must not overwrite it.
ORIGIN_HUMAN = "human"

#: Set when an automated producer proposed it (e.g. a portrait lookup pipeline).
ORIGIN_PIPELINE = "pipeline"

#: Rows one tenant-wide credits read will return before reporting truncation.
#:
#: Generous enough that a realistic tenant gets a complete register in one call,
#: bounded so the read cannot grow past what a 35-second API Lambda and a ~10 MB
#: API Gateway response can carry. The cap is visible to the caller through
#: ``has_more`` rather than silently applied — a compliance register that
#: understates what we display is worse than one that admits it is partial.
TENANT_ART_SCAN_LIMIT = 1000

_resource: Any = None


#: Control-table register of every art row in a tenant, so the credits surface is
#: one bounded query rather than a visit to every entity partition. Written and
#: deleted in the same transaction as the entity-partition ``ART#`` row.
ART_REGISTER_PREFIX = "ARTREG#"


def _dynamodb() -> Any:
    global _resource
    if _resource is None:
        _resource = boto3.resource("dynamodb")
    return _resource


def _table() -> Any:
    return _dynamodb().Table(ek.data_table_name())


def _control() -> Any:
    return _dynamodb().Table(ek.control_table_name())


def _art_key(tenant_id: str, entity_id: str, slot: str) -> dict[str, str]:
    return {"PK": ek.entity_pk(tenant_id, entity_id), "SK": ek.art_sk(slot)}


def _register_key(tenant_id: str, entity_id: str, slot: str) -> dict[str, str]:
    ek.entity_pk(tenant_id, entity_id)  # validates both ids
    return {
        "PK": ek.tenant_pk(tenant_id),
        "SK": f"{ART_REGISTER_PREFIX}{entity_id}#{ek.art_sk(slot)[4:]}",
    }


def _now() -> str:
    return datetime.now(UTC).isoformat()


class DisplayArtRepository:
    """Read and write the per-slot art provenance rows."""

    def get(self, tenant_id: str, entity_id: str, slot: str) -> dict[str, Any] | None:
        """The current art row for one slot, or ``None`` if the slot is empty."""
        response = _table().get_item(Key=_art_key(tenant_id, entity_id, slot), ConsistentRead=True)
        return response.get("Item")

    def list_for_entity(self, tenant_id: str, entity_id: str) -> list[dict[str, Any]]:
        """Every art row for one entity — what delete and merge enumerate.

        Unbounded, and safely so: the row count per entity is the slot vocabulary
        (three), not anything a caller can grow. Paginated anyway because a slot
        vocabulary that grows is cheaper to support here than to discover
        truncating silently later.
        """
        rows, _ = self._query(_table(), ek.entity_pk(tenant_id, entity_id), ek.ART, consistent=True)
        return rows

    def list_for_tenant(
        self, tenant_id: str, *, limit: int = TENANT_ART_SCAN_LIMIT
    ) -> tuple[list[dict[str, Any]], bool]:
        """Art rows in the tenant, bounded — what the credits surface reads.

        A Query on the control table's ``ARTREG#`` register, not a visit to every
        entity partition: the register row is written and deleted with the art row.

        **Bounded, and the bound is the point.** Unlike :meth:`list_for_entity`,
        this row count grows with the tenant — one row per entity per slot — so an
        exhaustive read is unbounded work behind a 35-second API Lambda and a
        ~10 MB response cap. It would work in every test and on every small tenant
        and fail on the largest one, which is the worst place for this to surface.

        Returns ``(rows, has_more)``. ``has_more`` is what lets the caller tell the
        user the register is incomplete instead of quietly presenting a truncated
        list as the whole of it — for a compliance register, understating what we
        display is the failure that matters.

        Returns ALL rows within the bound rather than only attributed ones:
        filtering here would push the definition of "needs a credit" into the data
        layer, and the caller already has to decide what to display — a CC0 image
        legally needs no credit but an operator may still want its provenance.
        """
        return self._query(_control(), ek.tenant_pk(tenant_id), ART_REGISTER_PREFIX, limit=limit)

    @staticmethod
    def _query(
        table: Any,
        pk: str,
        sk_prefix: str,
        *,
        limit: int | None = None,
        consistent: bool = False,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Page the prefix, stopping at ``limit`` rows if one is given.

        Returns ``(rows, has_more)``, where ``has_more`` means the prefix held more
        rows than the bound allowed — distinguished from simply reaching the end,
        so a caller can report truncation rather than inferring it from a count.
        """
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(pk) & Key("SK").begins_with(sk_prefix),
            "ConsistentRead": consistent,
        }
        while True:
            response = table.query(**kwargs)
            items.extend(response.get("Items", []))
            last = response.get("LastEvaluatedKey")
            if limit is not None and len(items) >= limit:
                # More may remain either in this page's overflow or behind the
                # cursor; both mean the same thing to the caller.
                return items[:limit], len(items) > limit or bool(last)
            if not last:
                return items, False
            kwargs["ExclusiveStartKey"] = last

    def stage_put(
        self,
        write: EntityWrite,
        tenant_id: str,
        entity_id: str,
        slot: str,
        *,
        object_key: str,
        media_path: str,
        content_type: str,
        content_hash: str,
        size_bytes: int,
        width: int,
        height: int,
        origin: str,
        created_by: str,
        created_by_run_id: str | None = None,
        source_asset_id: str | None = None,
        crop: dict[str, Any] | None = None,
        attribution: dict[str, Any] | None = None,
        ctx: ActivityContext | None = None,
    ) -> dict[str, Any]:
        """Add the art row, its register row and the ``art.set`` Activity to *write*.

        Nothing is sent: the caller commits *write*, which lets key art land in the
        SAME transaction as the metadata pointer it sets, so a failed
        validation can never leave an active art row behind. An unconditional put:
        the caller has already decided this write may happen, including the
        human-versus-pipeline precedence check.

        Returns the item as it will be written, so a route can echo it.
        """
        item: dict[str, Any] = {
            **_art_key(tenant_id, entity_id, slot),
            "tenant_id": tenant_id,
            "entity_id": entity_id,
            "slot": slot,
            "object_key": object_key,
            "media_path": media_path,
            "content_type": content_type,
            "content_hash": content_hash,
            "size_bytes": size_bytes,
            "width": width,
            "height": height,
            "origin": origin,
            "created_at": _now(),
            "created_by": created_by,
        }
        if created_by_run_id:
            item["created_by_run_id"] = created_by_run_id
        if source_asset_id:
            item["source_asset_id"] = source_asset_id
        if crop:
            # Provenance only — nothing renders it. The stored bytes are already
            # cropped, so this records the framing a future re-crop should open
            # with rather than anything the client has to apply.
            item["crop"] = crop
        if attribution:
            item["attribution"] = attribution
        register = {**item, **_register_key(tenant_id, entity_id, slot)}
        write.check(entity_id)
        write.put(item)
        write.put(register, table=CONTROL)
        write.activity(
            entity_id,
            "art.set",
            ctx=ctx,
            details={"slot": slot, "origin": origin},
            related=[{"kind": "asset", "id": source_asset_id}] if source_asset_id else None,
        )
        return item

    def stage_delete(
        self,
        write: EntityWrite,
        tenant_id: str,
        entity_id: str,
        slot: str,
        *,
        ctx: ActivityContext | None = None,
    ) -> None:
        """Add the art row delete, its register delete and ``art.removed`` to *write*."""
        write.check(entity_id)
        write.delete(_art_key(tenant_id, entity_id, slot))
        write.delete(_register_key(tenant_id, entity_id, slot), table=CONTROL)
        write.activity(entity_id, "art.removed", ctx=ctx, details={"slot": slot})

    def put(
        self, tenant_id: str, entity_id: str, slot: str, *, ctx: ActivityContext, **fields: Any
    ) -> dict[str, Any]:
        """Write (or replace) the art row for a slot in its own transaction.

        Key art uses :meth:`stage_put` instead, so the row commits with the metadata
        pointer. Keyword fields are those of :meth:`stage_put`.
        """
        write = EntityWrite(tenant_id, ctx)
        item = self.stage_put(write, tenant_id, entity_id, slot, **fields)
        write.commit()
        return item

    def delete(self, tenant_id: str, entity_id: str, slot: str, *, ctx: ActivityContext) -> None:
        """Remove one slot's row, with Activity. The S3 object is superseded separately."""
        write = EntityWrite(tenant_id, ctx)
        self.stage_delete(write, tenant_id, entity_id, slot)
        write.commit()

    def delete_all_for_entity(self, tenant_id: str, entity_id: str) -> list[str]:
        """Remove every art row for an entity, returning the object keys removed.

        The caller supersedes those objects. Split that way on purpose: this
        repository owns DynamoDB and nothing else, and the S3 side is best-effort
        while this is not. System cleanup (merge, Trash, erasure): no lifecycle
        check and no Activity, because the entity is already leaving.
        """
        rows = self.list_for_entity(tenant_id, entity_id)
        if not rows:
            return []
        object_keys = [str(row.get("object_key") or "") for row in rows]
        self._delete_rows(tenant_id, entity_id, [str(row.get("slot") or "") for row in rows])
        return [key for key in object_keys if key]

    @staticmethod
    def _delete_rows(tenant_id: str, entity_id: str, slots: list[str]) -> None:
        """Delete the art row and its register row for each slot, pairwise atomic."""
        for slot in slots:
            if not slot:
                continue
            transact(
                [
                    {
                        "Delete": {
                            "TableName": _table().name,
                            "Key": marshal(_art_key(tenant_id, entity_id, slot)),
                        }
                    },
                    {
                        "Delete": {
                            "TableName": _control().name,
                            "Key": marshal(_register_key(tenant_id, entity_id, slot)),
                        }
                    },
                ],
                entity_id,
            )
