"""Link a standalone asset into another asset as its next version.

An object explicitly linked as "the next version of asset X" (the
``medialake.version-of`` S3 annotation, or the ``medialake-version-of`` object tag) is
normally registered straight into X. When the link only appears after the object was
registered on its own (an annotation can only be written after upload), the object is
already a standalone asset. This moves it:

1. The target representation supersedes to version n + 1 with the source's bytes:
   its component points at the source's location (uri, S3 version id, hash, size),
   the target's previous locations are marked ``superseded``, and the source's LOCPTR
   is repointed at the target so later events for the object resolve to it.
2. Derived representations of the source (proxies, thumbnails already produced for
   it) move with it, recorded against the new source version.
3. The standalone asset is deleted: its remaining rows are removed and
   ``AssetPermanentlyDeleted`` is published with ``purge_type: "merged"``.

Refused when either asset is missing, when the two are the same asset, when the
target representation does not exist, or when the source has no single source
representation to move.
"""

from __future__ import annotations

from domain.versions import (
    refresh_current_version_content,
    refresh_version_summary,
    supersede_representation,
)

from shared_utilities.time_utils import utc_iso

#: Purposes that mark an asset's source representation (the one a link moves).
_SOURCE_PURPOSES = frozenset({"source_original", "source/original"})


class LinkRefused(ValueError):
    """The link cannot be made; the message says why."""


class LinkNotAllowed(LinkRefused):
    """The link is refused by an asset's lifecycle state or holds (409 ``INVALID_STATE``).

    Linking permanently deletes the source asset, so it must respect what a
    permanent delete respects: a held asset is never deleted, and only an active asset
    is merged or merged into.
    """

    def __init__(self, message: str, *, asset_id: str, state: str) -> None:
        super().__init__(message)
        self.asset_id = asset_id
        self.state = state


def _assert_linkable(core: dict, asset_id: str, *, role: str) -> None:
    from domain.lifecycle import LifecycleState, holds_of, state_of  # noqa: PLC0415

    state = state_of(core)
    if state is not LifecycleState.ACTIVE:
        raise LinkNotAllowed(
            f"{role} asset {asset_id} is {state.value}; only an active asset can be linked",
            asset_id=asset_id,
            state=state.value,
        )
    if role == "source" and holds_of(core):
        raise LinkNotAllowed(
            f"asset {asset_id} is under a hold; linking would delete it",
            asset_id=asset_id,
            state="held",
        )


def _source_representation(repo, tenant_id: str, asset_id: str) -> dict:
    reps = repo.list_representations(tenant_id, asset_id)
    sources = [r for r in reps if _SOURCE_PURPOSES & set(r.get("purposes") or [])]
    if len(sources) != 1:
        raise LinkRefused(
            f"asset {asset_id} has {len(sources)} source representations; exactly one can be "
            "linked as a version"
        )
    return sources[0]


def source_representation_id(repo, tenant_id: str, asset_id: str) -> str:
    """The id of ``asset_id``'s one source representation (``LinkRefused`` if not one)."""
    return _source_representation(repo, tenant_id, asset_id)["representation_id"]


def link_as_version(
    repo,
    *,
    tenant_id: str,
    source_asset_id: str,
    target_asset_id: str,
    target_rep_id: str,
    user_id: str,
) -> dict:
    """Move ``source_asset_id``'s source into ``target_asset_id/target_rep_id``.

    Returns ``{to_version, from_version, moved_derivatives, rows_purged, location,
    purposes, structure, size_bytes}``.
    """
    if source_asset_id == target_asset_id:
        raise LinkRefused("an asset cannot be linked as a version of itself")
    source_core = repo.find_meta_core(tenant_id, source_asset_id)
    if source_core is None:
        raise LinkRefused(f"asset {source_asset_id} not found")
    target_core = repo.find_meta_core(tenant_id, target_asset_id)
    if target_core is None:
        raise LinkRefused(f"version target asset {target_asset_id} not found")
    _assert_linkable(source_core, source_asset_id, role="source")
    _assert_linkable(target_core, target_asset_id, role="target")
    target_rep = repo.get_representation(tenant_id, target_asset_id, target_rep_id)
    if target_rep is None:
        raise LinkRefused(f"representation {target_rep_id} not found on {target_asset_id}")

    source_rep = _source_representation(repo, tenant_id, source_asset_id)
    source_rows = repo.get_representation_subtree(
        tenant_id, source_asset_id, source_rep["representation_id"]
    )
    source_components = [r for r in source_rows if r.get("entity_type") == "component"]
    source_locations = [r for r in source_rows if r.get("entity_type") == "location"]
    if len(source_components) != 1 or not source_locations:
        raise LinkRefused(f"asset {source_asset_id}'s source is not a single file with a location")
    source_component = source_components[0]
    source_location = source_locations[0]

    target_rows = repo.get_representation_subtree(tenant_id, target_asset_id, target_rep_id)
    target_components = [r for r in target_rows if r.get("entity_type") == "component"]
    if not target_components:
        raise LinkRefused(f"representation {target_rep_id} has no component to version")
    comp_id = target_components[0]["component_id"]

    res = supersede_representation(
        repo,
        tenant_id=tenant_id,
        asset_id=target_asset_id,
        rep_id=target_rep_id,
        new_content_hash=source_component.get("content_hash"),
        origin="link_as_version",
        user_id=user_id,
        changelog=f"Linked from asset {source_asset_id}",
        new_size=source_component.get("size_bytes"),
    )
    now = utc_iso()
    for row in target_rows:
        if (
            row.get("entity_type") == "location"
            and row.get("component_id") == comp_id
            and row.get("storage_status") != "superseded"
        ):
            repo.update_location(
                tenant_id,
                target_asset_id,
                target_rep_id,
                comp_id,
                row["location_id"],
                {"storage_status": "superseded", "updated_at": now},
            )
    component_updates = {
        k: source_component[k]
        for k in ("content_hash", "checksum_algorithm", "size_bytes")
        if source_component.get(k) is not None
    }
    if component_updates:
        repo.update_component(tenant_id, target_asset_id, target_rep_id, comp_id, component_updates)
    location = {
        k: v
        for k, v in source_location.items()
        if k
        not in ("PK", "SK", "entity_type", "tenant_id", "representation_id", "GSI1PK", "GSI1SK")
    }
    location["component_id"] = comp_id
    location["storage_status"] = "available"
    location["updated_at"] = now
    repo.put_location(tenant_id, target_asset_id, target_rep_id, comp_id, location)
    repo.put_locptr(
        tenant_id,
        location.get("provider", "s3"),
        location["uri"],
        asset_id=target_asset_id,
        rep_id=target_rep_id,
        comp_id=comp_id,
        loc_id=location["location_id"],
        content_hash=location.get("content_hash"),
        checksum_algorithm=source_component.get("checksum_algorithm"),
        connector_id=location.get("connector_id"),
    )

    moved = _move_derivatives(
        repo,
        tenant_id=tenant_id,
        source_asset_id=source_asset_id,
        source_rep_id=source_rep["representation_id"],
        target_asset_id=target_asset_id,
        target_rep_id=target_rep_id,
        target_version_id=res["to_version_id"],
    )
    refresh_current_version_content(
        repo, tenant_id=tenant_id, asset_id=target_asset_id, rep_id=target_rep_id
    )
    # The source asset's raw tags and named values describe the bytes the target now holds,
    # and they die with the source asset: the target's new version takes a copy first.
    source_version_id = source_rep.get("current_version_id")
    if source_version_id:
        repo.copy_embedded_blocks(
            tenant_id,
            source_asset_id,
            source_rep["representation_id"],
            source_version_id,
            target_asset_id,
            target_rep_id,
            res["to_version_id"],
        )
    rows_purged = repo.permanently_delete(tenant_id, source_asset_id)
    return {
        **res,
        "moved_derivatives": moved,
        "rows_purged": rows_purged,
        "location": location,
    }


def _move_derivatives(
    repo,
    *,
    tenant_id: str,
    source_asset_id: str,
    source_rep_id: str,
    target_asset_id: str,
    target_rep_id: str,
    target_version_id: str,
) -> list[str]:
    """Copy the source asset's derived representations onto the target.

    Each keeps its id, components, locations and version rows, now derived from the
    target representation at the new version, with its render in that version's slot.
    A target representation of the same id is left alone (it is not this
    asset's to overwrite).
    """
    moved: list[str] = []
    for rep in repo.list_representations(tenant_id, source_asset_id):
        rep_id = rep.get("representation_id")
        if not rep_id or rep_id == source_rep_id:
            continue
        if (rep.get("derived_from") or {}).get("representation_id") != source_rep_id:
            continue
        if repo.get_representation(tenant_id, target_asset_id, rep_id) is not None:
            continue
        clean = {
            k: v
            for k, v in rep.items()
            if k
            not in (
                "PK",
                "SK",
                "entity_type",
                "tenant_id",
                "GSI1PK",
                "GSI1SK",
                # The copy's version set starts empty here; each copied row moves it on.
                "versions_rev",
                "version_summary",
            )
        }
        clean["asset_id"] = target_asset_id
        clean["derived_from"] = {
            "representation_id": target_rep_id,
            "version_id": target_version_id,
        }
        clean["freshness"] = {
            **(rep.get("freshness") or {}),
            "source_version_id": target_version_id,
        }
        repo.put_representation(tenant_id, target_asset_id, clean)
        subtree = repo.get_representation_subtree(tenant_id, source_asset_id, rep_id)
        for row in subtree:
            body = {
                k: v
                for k, v in row.items()
                if k not in ("PK", "SK", "entity_type", "tenant_id", "representation_id")
            }
            if row.get("entity_type") == "component":
                repo.put_component(tenant_id, target_asset_id, rep_id, body)
            elif row.get("entity_type") == "location":
                repo.put_location(tenant_id, target_asset_id, rep_id, row["component_id"], body)
        for row in repo.list_representation_versions(tenant_id, source_asset_id, rep_id):
            body = {
                k: v
                for k, v in row.items()
                if k not in ("PK", "SK", "entity_type", "tenant_id", "representation_id")
            }
            body["asset_id"] = target_asset_id
            repo.put_representation_version(tenant_id, target_asset_id, rep_id, body)
        refresh_version_summary(repo, tenant_id=tenant_id, asset_id=target_asset_id, rep_id=rep_id)
        repo.put_derivative_slot(
            tenant_id,
            target_asset_id,
            rep_id,
            {
                "source_version_id": target_version_id,
                "rendered_at": rep.get("updated_at") or utc_iso(),
                "content_hash": rep.get("content_hash"),
                "size_bytes": rep.get("size_bytes"),
                "technical": rep.get("technical"),
                "created_by_run_id": rep.get("created_by_run_id"),
                "components": [
                    {
                        k: v
                        for k, v in r.items()
                        if k not in ("PK", "SK", "entity_type", "tenant_id")
                    }
                    for r in subtree
                    if r.get("entity_type") == "component"
                ]
                or None,
                "component_locations": [
                    {
                        k: v
                        for k, v in r.items()
                        if k not in ("PK", "SK", "entity_type", "tenant_id")
                    }
                    for r in subtree
                    if r.get("entity_type") == "location"
                ]
                or None,
            },
        )
        moved.append(rep_id)
    return moved
