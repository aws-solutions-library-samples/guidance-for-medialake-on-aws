"""What happens to presentation art when two identities merge, or one is deleted.

Merge: **newest art wins.** If the loser's art in a slot is newer than the
survivor's — or the survivor has none — the survivor adopts it. Otherwise the
survivor keeps what it has. Either way the loser's rows go and its objects are
tagged, so the loser stops carrying art of a person whose canonical identity is
now somewhere else.

Two details that are easy to get wrong and expensive to discover later:

1. **Adoption COPIES the object into the survivor's prefix.** Pointing the
   survivor at an object under ``tenant/{t}/entity/{loser}/`` would work
   perfectly — until someone erased the loser, at which point the prefix delete
   would take the survivor's poster with it. The copy is server-side and derives
   its destination from the provenance row's content hash, so no bytes move
   through this Lambda.

2. **Losing art is superseded, not deleted.** It stays recoverable for the
   retention window, which is what makes a wrong merge undoable. Erasure is the
   one path that hard-deletes, because there the whole point is that nothing
   survives.

"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger
from domain.activity import ActivityContext
from domain.events import patch_written_events
from domain.metadata_service import apply_metadata_patch
from infra.display_art_repository import DisplayArtRepository
from infra.namespace_config_resolver import NamespaceConfigWriteModeResolver
from infra.repositories import EntityRepository, entity_type_partition_order
from infra.schema_validator_adapter import CompiledSchemaValidator

from shared_utilities.display_art import copy_art_to_owner, mark_superseded

logger = Logger(child=True)

#: ``ownerType`` segment of a display key for an entity. Must match
#: ``routes/key_art.OWNER_TYPE`` — the same object is addressed from both.
OWNER_TYPE = "entity"


def _display_bucket() -> str:
    return os.environ.get("DISPLAY_BUCKET", "").strip()


def _key_art_target(
    repository: EntityRepository, tenant_id: str, entity_type_id: str
) -> tuple[str, str] | None:
    """``(namespace, field)`` the art path lives in for a type, or ``None``.

    Duplicated from the route rather than shared, because the route resolves it
    from a request it has already validated and this resolves it for an entity it
    was handed. Keeping them separate avoids a route-to-route import; keeping them
    IDENTICAL matters, so both read the same two attributes off the same type row.
    """
    for partition in entity_type_partition_order(tenant_id):
        for row in repository.list_entity_types(partition):
            if row.get("entity_type_id") != entity_type_id:
                continue
            namespace = row.get("source_schema_id")
            field = row.get("thumbnail_field")
            if namespace and field:
                return str(namespace), str(field)
            return None
    return None


def merge_key_art(
    *,
    tenant_id: str,
    loser_entity_id: str,
    winner_entity_id: str,
    user_id: str,
    ctx: ActivityContext,
    entities: EntityRepository | None = None,
    art: DisplayArtRepository | None = None,
) -> dict[str, Any]:
    """Move the loser's art onto the survivor where it is newer, then clear it.

    Best-effort as a whole: the merge itself has already happened and is the
    important write. A failure here leaves the loser holding an art row nobody
    browses to, which the next merge or an erasure resolves — a much better outcome
    than failing a merge a human just confirmed.

    Returns a summary for the caller to log: ``{"adopted": [...], "released": n}``.
    """
    bucket = _display_bucket()
    if not bucket:
        return {"adopted": [], "released": 0, "skipped": "display bucket not configured"}

    entities = entities or EntityRepository()
    art = art or DisplayArtRepository()

    loser_rows = art.list_for_entity(tenant_id, loser_entity_id)
    if not loser_rows:
        return {"adopted": [], "released": 0}

    adopted: list[str] = []
    for index, loser_row in enumerate(loser_rows, start=1):
        slot = str(loser_row.get("slot") or "")
        if not slot:
            continue
        try:
            if _adopt_if_newer(
                bucket=bucket,
                tenant_id=tenant_id,
                winner_entity_id=winner_entity_id,
                loser_row=loser_row,
                user_id=user_id,
                ctx=ctx.child(index),
                entities=entities,
                art=art,
            ):
                adopted.append(slot)
        except Exception:  # noqa: BLE001 — bookkeeping must not fail a merge
            logger.exception(
                "Could not move presentation art to the surviving identity",
                extra={
                    "loser": loser_entity_id,
                    "winner": winner_entity_id,
                    "slot": slot,
                },
            )

    released = _release(bucket=bucket, tenant_id=tenant_id, entity_id=loser_entity_id, art=art)
    logger.info(
        "Presentation art settled after a merge",
        extra={
            "loser": loser_entity_id,
            "winner": winner_entity_id,
            "adopted": adopted,
            "released": released,
        },
    )
    return {"adopted": adopted, "released": released}


def _adopt_if_newer(
    *,
    bucket: str,
    tenant_id: str,
    winner_entity_id: str,
    loser_row: dict[str, Any],
    user_id: str,
    ctx: ActivityContext,
    entities: EntityRepository,
    art: DisplayArtRepository,
) -> bool:
    """Give the survivor the loser's art for one slot, if the loser's is newer."""
    slot = str(loser_row["slot"])
    winner_row = art.get(tenant_id, winner_entity_id, slot)
    if winner_row and str(winner_row.get("created_at") or "") >= str(
        loser_row.get("created_at") or ""
    ):
        # The survivor's own choice is at least as recent. Newest wins, and that is
        # the survivor — nothing to do. Note the comparison is on ISO-8601 strings,
        # which sort chronologically, and a tie favours the survivor because it is
        # the identity that continues to exist.
        return False

    winner = entities.get(tenant_id, winner_entity_id)
    if winner is None:
        return False
    target = _key_art_target(entities, tenant_id, str(winner.get("entity_type_id") or ""))
    if target is None:
        # The survivor's type cannot carry art (a template-imported V2 block, say).
        # Copying the object would leave bytes nothing can render.
        return False
    namespace, field = target

    copied = copy_art_to_owner(
        bucket=bucket,
        source_key=str(loser_row.get("object_key") or ""),
        tenant_id=tenant_id,
        owner_type=OWNER_TYPE,
        owner_id=winner_entity_id,
        slot=slot,
        content_hash=str(loser_row.get("content_hash") or ""),
        content_type=str(loser_row.get("content_type") or ""),
    )
    if copied is None:
        return False

    art.put(
        tenant_id,
        winner_entity_id,
        slot,
        object_key=copied.key,
        media_path=copied.media_path,
        content_type=str(loser_row.get("content_type") or ""),
        content_hash=str(loser_row.get("content_hash") or ""),
        size_bytes=int(loser_row.get("size_bytes") or 0),
        width=int(loser_row.get("width") or 0),
        height=int(loser_row.get("height") or 0),
        origin=str(loser_row.get("origin") or "human"),
        created_by=user_id,
        source_asset_id=loser_row.get("source_asset_id"),
        crop=loser_row.get("crop"),
        attribution=loser_row.get("attribution"),
        ctx=ctx.child(1),
    )

    # The governed write, so the survivor's poster actually changes and the
    # indexer refreshes its card. ``pipeline_authority=True`` because the actor
    # here is the merge itself: a human confirmed the merge through a route that
    # checked their transition capability, and this write is a CONSEQUENCE of that
    # decision rather than a separate metadata edit needing its own namespace
    # grant. Requiring one would mean a merge silently left the poster stale for
    # anyone without metadata-write on that namespace.
    apply_metadata_patch(
        entities,
        tenant_id=tenant_id,
        entity_id=winner_entity_id,
        patch={namespace: {field: copied.media_path}},
        user_id=user_id,
        validator=CompiledSchemaValidator(),
        write_mode_resolver=NamespaceConfigWriteModeResolver(),
        grants={},
        resource_tenant_id=tenant_id,
        grant_tenant_id=tenant_id,
        scope="entity",
        pipeline_authority=True,
        ctx=ctx.child(2),
        events_for=patch_written_events(tenant_id, winner_entity_id, user_id),
    )

    # The survivor's PREVIOUS object is now unreferenced.
    if winner_row:
        previous = str(winner_row.get("object_key") or "")
        if previous and previous != copied.key:
            mark_superseded(bucket=bucket, key=previous)
    return True


def _release(*, bucket: str, tenant_id: str, entity_id: str, art: DisplayArtRepository) -> int:
    """Drop an entity's art rows and tag its objects for reclamation.

    Tag rather than delete: within the retention window the objects are still
    there, so an operator who merged the wrong pair can recover the art. Erasure
    deletes instead — see the ``art`` step in the erasure worker.
    """
    object_keys = art.delete_all_for_entity(tenant_id, entity_id)
    released = 0
    for key in object_keys:
        if mark_superseded(bucket=bucket, key=key):
            released += 1
    return released


def release_key_art(
    *, tenant_id: str, entity_id: str, art: DisplayArtRepository | None = None
) -> int:
    """Public entry point for "this entity is gone; let its art be reclaimed".

    Used by the delete path. Erasure does NOT use this — it needs the objects gone
    rather than merely reclaimable, and it deletes by prefix so that superseded
    objects still inside the retention window go too.
    """
    bucket = _display_bucket()
    if not bucket:
        return 0
    return _release(
        bucket=bucket, tenant_id=tenant_id, entity_id=entity_id, art=art or DisplayArtRepository()
    )
