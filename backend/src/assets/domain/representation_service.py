"""Representation domain services.

Contains:

- :func:`register_representation` — create an additive Representation.
- :func:`add_or_replace_component` — the SINGLE component writer, shared by
  registration and the add-component route.
- :func:`reclassify_representation` — zero-copy promote: change purposes/technical
  with NO version bump.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence

from aws_lambda_powertools import Logger
from domain.purposes import assert_reclassify_allowed, order_purposes
from domain.representation import RepresentationStructure
from domain.representation_request import (
    ComponentIn,
    RegisterRepresentationRequest,
    location_fields,
)
from domain.roles import (
    ComponentSlot,
    Role,
    RoleError,
    assert_role_allowed,
    component_id_for,
    location_id_for,
)
from domain.source_renditions import RenditionReadOnly, is_rendition_representation
from domain.technical import validate_technical
from domain.versions import (
    first_version,
    refresh_current_version_content,
    refresh_version_summary,
    supersede_representation,
)

from shared_utilities import new_id
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)

# ---------------------------------------------------------------------------
# Size accounting
# ---------------------------------------------------------------------------


#: Unit separator — the platform-wide identity convention, same as
#: ``embedding_sets._SEPARATOR``. A separator that cannot occur inside any field is what
#: stops ("a", "bc") and ("ab", "c") hashing alike.
_SEPARATOR = "\x1f"

#: Algorithm behind ``_representation_content_hash``. Recorded alongside the value because
#: dedup and comparison key on (algorithm, value) — a stored digest whose algorithm is unknown
#: cannot safely be compared with a freshly computed one.
_REPRESENTATION_HASH_ALGORITHM = "SHA256"

#: Record separator, for joining the per-component strings that are themselves
#: ``_SEPARATOR``-joined. Reusing one separator for both levels would let a component whose
#: role contained the separator forge a second component.
_RECORD_SEPARATOR = "\x1e"


class RepresentationContentHashRequiredError(ValueError):
    """A representation was re-registered without a content hash, so no decision is possible.

    Reached only when the representation already exists, which means the producer chose the
    id deliberately (identity-addressed). Without a hash on the incoming components there is
    no way to tell "same bytes, nothing to do" from "the bytes changed" — and guessing either
    way is a silent fault: guessing *same* discards a real re-render, guessing *changed*
    versions on every run. Producers with random ids never re-register an id and so never
    reach this.
    """


def _representation_content_hash(components) -> str | None:
    """A single hash standing for the content of every component, or None if undecidable.

    Returns None when any component reports no hash: a representation is only as decidable
    as its least-known component, and a digest over a partial set would compare equal to a
    genuinely different representation that happened to share the known part.

    Each component contributes its identity as well as its hash, so the digest notices two
    components swapping bytes. Sorted, because component order in a request is the
    producer's business and must not change the representation's identity. The algorithm is
    part of the input because dedup keys on (algorithm, value) — a CRC64NVME value and a
    SHA-256 value are not comparable and must not be able to collide.
    """
    records = []
    for comp in components:
        if not comp.content_hash:
            return None
        records.append(
            _SEPARATOR.join(
                (
                    comp.kind,
                    comp.role or "",
                    str(comp.sequence or ""),
                    comp.checksum_algorithm,
                    comp.content_hash,
                )
            )
        )
    if not records:
        return None
    joined = _RECORD_SEPARATOR.join(sorted(records))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def representation_size(components: Sequence[dict]) -> int | None:
    """The representation's size as the sum of its components', or ``None``.

    ``None`` when any component's size is unknown, deliberately: a partial sum is a
    wrong number wearing the authority of a right one. "We do not know" is the honest
    answer and a caller can act on it; an undercount cannot be distinguished from a
    small asset.

    Derived rather than stored-once because adding a component does not bump the
    representation version, so a single intake-supplied total goes stale the moment a
    node adds a stem — which it did.
    """
    if not components:
        return None
    total = 0
    for component in components:
        size = component.get("size_bytes")
        if size is None:
            return None
        total += int(size)
    return total


# ---------------------------------------------------------------------------
# Component writing — one implementation, two callers
# ---------------------------------------------------------------------------


def _resolve_role(
    comp_in: ComponentIn,
    *,
    structure: RepresentationStructure,
    component_count: int,
) -> Role:
    """The component's validated role.

    A ``single_file`` representation carrying exactly one component has one legal
    slot, so an omitted role resolves to ``primary`` by derivation from the structure
    — there is nothing else it could be. Every other structure has real choices, so an
    omitted role is refused rather than guessed.
    """
    if comp_in.role:
        return assert_role_allowed(comp_in.role, structure)
    if structure is RepresentationStructure.SINGLE_FILE and component_count == 1:
        return Role(ComponentSlot.PRIMARY)
    raise RoleError(
        f"a component on a {structure.value} representation must declare a role; "
        f"legal slots: {', '.join(sorted(s.value for s in _legal(structure)))}"
    )


def _legal(structure: RepresentationStructure) -> frozenset[ComponentSlot]:
    from domain.roles import legal_slots

    return legal_slots(structure)


def component_rows(
    representation_id: str,
    comp_in: ComponentIn,
    *,
    structure: RepresentationStructure,
    component_count: int = 1,
) -> tuple[dict, list[dict]]:
    """Build one component row and its location rows, with derived identity.

    Returns ``(component, locations)``. The component id is derived from
    ``(representation_id, role)`` so writing the same role twice targets the same
    component: an interrupted or redelivered run collapses into one component instead
    of appending a duplicate. Location ids are derived from the component id and the
    location's URI for the same reason — a retried write re-derives the same id.
    """
    role = _resolve_role(comp_in, structure=structure, component_count=component_count)
    comp_id = component_id_for(representation_id, role)
    component = {
        "component_id": comp_id,
        "kind": comp_in.kind,
        "role": str(role),
        "layout": comp_in.layout,
        "content_hash": comp_in.content_hash,
        "checksum_algorithm": comp_in.checksum_algorithm,
        "format": comp_in.format,
        "size_bytes": comp_in.size_bytes,
        # No `channel_layout`: it is a per-TRACK fact and lives on the
        # Tier 2 track record.
        "sequence": comp_in.sequence,
    }
    locations = [
        {
            "location_id": location_id_for(comp_id, loc_in.provider, loc_in.uri),
            "component_id": comp_id,
            **location_fields(loc_in),
            "content_hash": comp_in.content_hash,
            "storage_class": loc_in.storage_class,
            "storage_status": "available",
        }
        for loc_in in comp_in.locations
    ]
    return component, locations


def add_or_replace_component(
    repo,
    *,
    tenant_id: str,
    asset_id: str,
    representation_id: str,
    structure: RepresentationStructure | str,
    comp_in: ComponentIn,
) -> dict:
    """Upsert one component onto an existing representation, then restate the size.

    Idempotent by identity: the same role written twice is one component. A write
    carrying the same ``content_hash`` as the stored component changes nothing but is
    still safe to repeat; a different hash replaces that role's essence, which is what
    regenerating a track means.

    Returns ``{component_id, role, replaced, size_bytes}`` where ``replaced`` says
    whether a component already occupied that role — the caller needs it to choose
    between the added and replaced events.
    """
    structure = RepresentationStructure(structure)
    component, locations = component_rows(
        representation_id, comp_in, structure=structure, component_count=1
    )
    comp_id = component["component_id"]

    existing = repo.get_component(tenant_id, asset_id, representation_id, comp_id)
    repo.put_component(tenant_id, asset_id, representation_id, component)
    for location in locations:
        repo.put_location(tenant_id, asset_id, representation_id, comp_id, location)
    # Same reasoning as in `register_representation`: keep the live tree naming the current
    # bytes when a re-render lands at a new content-addressed key.
    prune = getattr(repo, "prune_component_locations", None)
    if prune is not None:
        prune(
            tenant_id,
            asset_id,
            representation_id,
            comp_id,
            [loc["location_id"] for loc in locations],
        )

    size = restate_representation_size(
        repo,
        tenant_id=tenant_id,
        asset_id=asset_id,
        representation_id=representation_id,
    )
    return {
        "component_id": comp_id,
        "role": component["role"],
        "replaced": existing is not None,
        "location_ids": [loc["location_id"] for loc in locations],
        "size_bytes": size,
    }


def restate_representation_size(
    repo, *, tenant_id: str, asset_id: str, representation_id: str
) -> int | None:
    """Recompute and persist the representation's size from its components.

    Called on every component add, replace and remove. Adding a component does not
    bump the representation version, so nothing else would ever correct the total —
    which is how a single intake-supplied number stayed authoritative and wrong.
    """
    components = repo.get_components(tenant_id, asset_id, representation_id)
    size = representation_size(components)
    repo.update_representation(tenant_id, asset_id, representation_id, {"size_bytes": size})
    return size


def _record_missing_size(
    repo,
    *,
    tenant_id: str,
    asset_id: str,
    rep_id: str,
    structure: RepresentationStructure,
    derived_size: int | None,
) -> None:
    """Give a re-registered representation the size it was created without.

    Runs on the reaffirm and hash-adopt paths only, when the stored row has no size. Same
    reasoning as adopting a first content hash: the bytes are unchanged, so the number is a
    statement of fact about them rather than a new version, and no version is bumped. A
    known size is never overwritten here (a supersede already re-stamps it), and nothing is
    written while the size is still unknown.

    A ``single_file`` representation has exactly one component, the one this call just
    wrote, so its size is ``derived_size``. Any other structure is re-derived from the
    STORED components, the rule ``restate_representation_size`` applies: a node may have
    added a component since the representation was registered, and a sum over only the
    components in this request would undercount it.
    """
    if structure is RepresentationStructure.SINGLE_FILE:
        size = derived_size
    else:
        size = representation_size(repo.get_components(tenant_id, asset_id, rep_id))
    if size is not None:
        repo.update_representation(tenant_id, asset_id, rep_id, {"size_bytes": size})


# ---------------------------------------------------------------------------
# reclassify_representation
# ---------------------------------------------------------------------------


def reclassify_representation(
    asset_id: str,
    representation_id: str,
    *,
    add_purposes: list[str] | None = None,
    remove_purposes: list[str] | None = None,
    technical: dict | None = None,
    status: str | None = None,
    tenant_id: str = "",
    repo,
) -> dict:
    """Change a representation's purposes / technical metadata with NO version bump.

    This is the "promote" operation: bytes are unchanged, only classification
    attributes are. The source invariants are enforced by
    :func:`~domain.purposes.assert_reclassify_allowed`.

    Raises:
        LookupError: Representation not found.
        PurposeForbiddenError: The change would violate a source invariant.
        UnknownPurposeError: A purpose outside the registry was named.
    """
    add_purposes = add_purposes or []
    remove_purposes = remove_purposes or []

    rep = repo.get_representation(tenant_id, asset_id, representation_id)
    if rep is None:
        raise LookupError("representation not found")
    if is_rendition_representation(representation_id, rep):
        # Nobody adds or removes a rendition's purposes by hand.
        raise RenditionReadOnly(representation_id)

    assert_reclassify_allowed(
        current=rep["purposes"],
        add=add_purposes,
        remove=remove_purposes,
    )

    new_purposes = order_purposes((set(rep["purposes"]) | set(add_purposes)) - set(remove_purposes))

    if technical:
        # The stored components are read only when an entry names one: reclassify reads
        # only the representation row otherwise.
        technical = validate_technical(
            technical,
            lambda: (
                c["component_id"]
                for c in repo.get_components(tenant_id, asset_id, representation_id)
                if c.get("component_id")
            ),
        )

    technical_changed = bool(technical)
    merged_technical = {**rep.get("technical", {}), **(technical or {})}

    repo.update_representation(
        tenant_id,
        asset_id,
        representation_id,
        {
            "purposes": new_purposes,
            "technical": merged_technical,
            "status": status if status is not None else rep["status"],
        },
    )

    return {
        "asset_id": asset_id,
        "representation_id": representation_id,
        "purposes": new_purposes,
        "version_id": rep.get("current_version_id"),
        "technical_changed": technical_changed,
    }


# ---------------------------------------------------------------------------
# register_representation
# ---------------------------------------------------------------------------


def _source_version_id(req: RegisterRepresentationRequest) -> str | None:
    """The source version these bytes were made from (``derivedFrom.versionId``)."""
    return req.derived_from.version_id if req.derived_from else None


def _write_derivative_slot(
    repo,
    *,
    tenant_id: str,
    asset_id: str,
    rep_id: str,
    source_version_id: str,
    rep: dict,
    components: list[dict],
    locations: list[dict],
    run_id: str | None,
) -> dict:
    """Record this render as the derivative's slot for its source version.

    A render fills the slot of the version it was made from whenever it arrives; a
    re-render for the same source version replaces it. Retention drops the slot with
    its source version.
    """
    slot = {
        "source_version_id": source_version_id,
        "rendered_at": utc_iso(),
        "content_hash": rep.get("content_hash"),
        "size_bytes": rep.get("size_bytes"),
        "technical": rep.get("technical"),
        "created_by_run_id": run_id,
        "components": components or None,
        "component_locations": locations or None,
    }
    repo.put_derivative_slot(tenant_id, asset_id, rep_id, slot)
    return slot


_SLOT_COMPONENT_FIELDS = frozenset(
    {"component_id", "role", "kind", "format", "content_hash", "checksum_algorithm", "size_bytes"}
)
_SLOT_LOCATION_FIELDS = frozenset(
    {
        "component_id",
        "location_id",
        "root_id",
        "key",
        "provider",
        "uri",
        "content_hash",
        "object_version_id",
        "storage_class",
        "storage_status",
        "origin",
    }
)


def _source_is_older(
    repo, *, tenant_id: str, asset_id: str, source_rep_id: str, older: str, newer: str
) -> bool:
    """Whether source version ``older`` sorts before ``newer`` (storage order)."""
    order = {
        row["version_id"]: row.get("order_key") or ""
        for row in repo.list_representation_versions(tenant_id, asset_id, source_rep_id)
    }
    if older not in order or newer not in order:
        return False
    return order[older] < order[newer]


def register_representation(
    repo,
    *,
    tenant_id: str,
    asset_id: str,
    req: RegisterRepresentationRequest,
    user_id: str,
    provenance: dict | None = None,
) -> dict:
    """Register an additive representation with its components and locations.

    A registration that CREATES a representation and then fails deletes what it wrote
    before re-raising, so a retry starts clean. The rows are written one by one, and a
    caller that sends no ``representationId`` gets a fresh id on every attempt: without
    this, each retry after a failed version-row or component write left one more
    representation with no components (a float in ``technical`` once left twelve per
    audio asset). A failure while re-registering an EXISTING representation deletes
    nothing; that path only upserts rows the representation already owned.
    """
    created: list[str] = []
    try:
        return _register_representation(
            repo,
            tenant_id=tenant_id,
            asset_id=asset_id,
            req=req,
            user_id=user_id,
            provenance=provenance,
            created=created,
        )
    except Exception:
        for rep_id in created:
            _discard_partial_representation(repo, tenant_id, asset_id, rep_id)
        raise


def _discard_partial_representation(repo, tenant_id: str, asset_id: str, rep_id: str) -> None:
    """Best-effort delete of a representation this call created; never masks the cause."""
    try:
        deleted = repo.delete_representation_rows(tenant_id, asset_id, rep_id)
    except Exception:
        logger.exception(
            "could not discard a partially registered representation",
            extra={"asset_id": asset_id, "representation_id": rep_id},
        )
        return
    logger.warning(
        "discarded a partially registered representation",
        extra={"asset_id": asset_id, "representation_id": rep_id, "rows_deleted": deleted},
    )


def _register_representation(
    repo,
    *,
    tenant_id: str,
    asset_id: str,
    req: RegisterRepresentationRequest,
    user_id: str,  # noqa: ARG001
    provenance: dict | None = None,
    created: list[str],
) -> dict:
    """The registration itself; ``created`` receives the id of a representation it mints."""
    # Enforce the source invariants before writing: reuse the reclassify guard with
    # current=[] (a fresh rep has no purposes yet), add=req.purposes. That correctly
    # ALLOWS ["master/preservation"] while REJECTING any set holding both
    # source/original and a master/* purpose.
    assert_reclassify_allowed(current=[], add=list(req.purposes))

    structure = RepresentationStructure(req.structure)

    # Allow a client-supplied representation_id (idempotency + identity-addressed
    # producers that must know the id before writing the object key, e.g. the
    # MediaConvert proxy finalize copying to derived_proxy_key(...,rep_id,...)).
    rep_id = req.representation_id or f"rep-{new_id()[:8]}"

    # Components are built BEFORE the representation is written so a bad role fails
    # the whole call rather than leaving a representation with no usable components.
    built = [
        component_rows(rep_id, comp_in, structure=structure, component_count=len(req.components))
        for comp_in in req.components
    ]

    # The technical shape is checked before anything is written; an entry may name only a
    # component this registration builds. Both the create and the supersede path write it.
    req.technical = validate_technical(
        req.technical, frozenset(component["component_id"] for component, _ in built)
    )

    roles = [component["role"] for component, _ in built]
    duplicates = {role for role in roles if roles.count(role) > 1}
    if duplicates:
        raise RoleError(
            "two components claim the same role in one representation: "
            f"{', '.join(sorted(duplicates))} — a role is a slot, and a slot holds one component"
        )

    # A representation's only component IS its essence, so the size the producer measured
    # for the representation is that component's size — the attribution connector ingest
    # makes (`asset_request_to_representation`). Producers measure the object they wrote
    # and send that number once, as the request's `sizeBytes`; no node puts a size on a
    # component. Without this the derivation below found every component sizeless and
    # every pipeline-made representation recorded no size. It goes on the COMPONENT rather
    # than only on the representation because the representation's size is re-derived from
    # its components on every component add, replace and remove. Never apportioned across
    # several components, and never over a size the component reported itself.
    if req.size_bytes is not None and len(built) == 1 and built[0][0].get("size_bytes") is None:
        built[0][0]["size_bytes"] = req.size_bytes

    # Size derived from the components, used both for a created representation and for a
    # superseded version so the two record the same basis.
    derived_size = representation_size([c for c, _ in built]) if built else req.size_bytes

    # --- create, no-op, or supersede ---------------------------------------------------
    # The decision lives here rather than in producers: a producer doing GET-then-POST
    # races another run between the two calls, and four producers would need four copies of
    # the same logic. A single ConsistentRead get_item on a known key — not a query, because
    # identity-addressed ids are derived rather than searched for.
    existing = repo.get_representation(tenant_id, asset_id, rep_id)
    incoming_hash = _representation_content_hash(req.components)
    superseded_from: str | None = None
    version_id: str | None = None
    source_version_id = _source_version_id(req)
    # A render for an OLDER source version than the one the
    # derivative currently serves is kept in its own slot and never becomes current.
    overtaken = False
    if existing is not None and source_version_id is not None:
        stored_source = (existing.get("freshness") or {}).get("source_version_id")
        if stored_source and stored_source != source_version_id:
            overtaken = _source_is_older(
                repo,
                tenant_id=tenant_id,
                asset_id=asset_id,
                source_rep_id=req.derived_from.representation_id,
                older=source_version_id,
                newer=stored_source,
            )
    if existing is not None and overtaken:
        # The slot is written below; META and the live rows stay as they are.
        version_id = existing.get("current_version_id")
    elif existing is not None:
        # The representation's own content hash. Falls back to the legacy
        # `freshness.source_content_hash`, which the ingest path has always written and which
        # holds the same value for a source_original representation (its own bytes ARE the
        # ingested source). Without the fallback those rows would take the adopt branch once
        # unnecessarily.
        stored_hash = existing.get("content_hash") or (existing.get("freshness") or {}).get(
            "source_content_hash"
        )
        if incoming_hash is None:
            raise RepresentationContentHashRequiredError(
                f"representation {rep_id} already exists and the incoming components report "
                "no content hash, so whether the bytes changed cannot be determined. Send "
                "contentHash (with checksumAlgorithm) on every component."
            )
        if stored_hash is None:
            # First re-registration since hashes existed. The bytes cannot be compared, but
            # they also cannot have diverged unnoticed: producers still write to a fixed key,
            # so the object now IS the incoming bytes. Recording the hash is therefore a
            # statement of fact rather than a guess, and it makes the next run decidable.
            # Deliberately not a version bump — nothing is known to have changed.
            repo.update_representation(
                tenant_id,
                asset_id,
                rep_id,
                {
                    "content_hash": incoming_hash,
                    "checksum_algorithm": _REPRESENTATION_HASH_ALGORITHM,
                },
            )
        elif stored_hash != incoming_hash:
            # THE BYTES CHANGED, SO THIS IS A NEW VERSION OF THE SAME REPRESENTATION.
            #
            # This used to refuse here, because object keys still carried a fixed `/v1/` segment
            # and a version record would have described bytes the newer render had already
            # overwritten. Producers now content-address their keys, so both renders' bytes
            # coexist and the version history resolves.
            #
            # Superseding BEFORE the component upsert below is load-bearing: the snapshot
            # captures the location rows as they stand, and the upsert repoints them at the
            # new render. Reversing the order would snapshot the new URIs and lose the prior
            # version's bytes from the catalog.
            outcome = supersede_representation(
                repo,
                tenant_id=tenant_id,
                asset_id=asset_id,
                rep_id=rep_id,
                new_content_hash=incoming_hash,
                origin="register_run",
                user_id=user_id,
                new_size=derived_size,
                produced_by=(
                    req.produced_by.model_dump(exclude_none=True) if req.produced_by else None
                ),
                # What the producer measured on THESE bytes, and what it made them from. A
                # re-render from a better source must not keep claiming the old one. Passing
                # the request values preserves exact-generation snapshot ordering while the
                # version service merges technical enrichment and replaces or clears lineage.
                new_technical=req.technical,
                new_derived_from=req.derived_from.stored() if req.derived_from else None,
            )
            version_id = outcome["to_version_id"]
            superseded_from = outcome["from_version_id"]
            if source_version_id is not None:
                freshness = dict(
                    (repo.get_representation(tenant_id, asset_id, rep_id) or {}).get("freshness")
                    or {}
                )
                freshness["source_version_id"] = source_version_id
                repo.update_representation(tenant_id, asset_id, rep_id, {"freshness": freshness})
        # The representation row is deliberately NOT re-put on any of these paths. An
        # unconditional put would reset the version and drop freshness/changelog from a
        # representation that had been superseded. Components below are still upserted so a
        # changed location is picked up.
        if superseded_from is None:
            version_id = existing.get("current_version_id")
    else:
        rep = {
            "representation_id": rep_id,
            "asset_id": asset_id,
            "purposes": order_purposes(req.purposes),
            "structure": structure.value,
            "technical": req.technical,
            # Derived from the components (a lone component carries the request's size, see
            # above); the request-level size_bytes is used directly only when the
            # representation carries no components to derive from.
            "size_bytes": derived_size,
            "status": "active",
            "effective_storage_class": "STANDARD",
            "effective_storage_status": "available",
            "content_hash": incoming_hash,
            "checksum_algorithm": _REPRESENTATION_HASH_ALGORITHM if incoming_hash else None,
        }
        if req.derived_from:
            rep["derived_from"] = req.derived_from.stored()
        if source_version_id is not None:
            # The source version these bytes were made from: retention prunes this
            # render with its source, and the UI groups derivatives under it.
            rep["freshness"] = {"source_version_id": source_version_id}
        if provenance:
            # The ONE provenance stamp (contract `provenance`), built by the route
            # from the verified run; rows/components reference the representation.
            rep["provenance"] = provenance
        if req.produced_by:
            # PERSISTED shape stays snake_case (single-table convention, and
            # ``_stamp_run_attribution`` reads ``pipeline_run_id``). Only the EVENT
            # payload is camelCased, via ``to_event_dict()`` at the publish site.
            rep["produced_by"] = req.produced_by.model_dump(exclude_none=True)
            # Per-version run attribution: version 1 of a run-produced rep names its
            # execution, the same field the supersede path stamps on vN.
            if req.produced_by.pipeline_run_id:
                rep["created_by_run_id"] = req.produced_by.pipeline_run_id
        first = first_version(
            tenant_id=tenant_id,
            asset_id=asset_id,
            representation=rep,
            components=[],
            locations=[],
            object_modified_at=None,
            sequencer=None,
            produced_by=rep.get("produced_by"),
        )
        rep["current_version_id"] = first["version_id"]
        # Recorded before the first write, so a failure anywhere after it is cleaned up.
        created.append(rep_id)
        repo.put_representation(tenant_id, asset_id, rep)
        repo.put_representation_version(tenant_id, asset_id, rep_id, first)
        refresh_version_summary(repo, tenant_id=tenant_id, asset_id=asset_id, rep_id=rep_id)
        version_id = first["version_id"]

    # Components are returned as self-describing records, not bare ids: the caller
    # publishes them on RepresentationRegistered, and a consumer holding only
    # `comp-9f2a1c` would have to re-read the asset tree to learn it is the video
    # track. kind/format/role are already in hand here, so carrying them is free.
    components: list[dict] = []
    # The locations written, keyed by the uri they point at. Returned because a
    # caller registering an INTAKE object needs to mint its LOCPTR and the
    # pointer is (uri -> asset, rep, component, location) — the location id exists
    # only here, and without it the landed object has no identity pointer and a
    # re-ingest of the same uri resolves NEW_ASSET and mints a duplicate.
    written_locations: list[dict] = []
    for component, locations in built:
        components.append(
            {
                "component_id": component["component_id"],
                "kind": component["kind"],
                "format": component["format"],
                "role": component["role"],
            }
        )
        if overtaken:
            # The newer render stays live: this one is recorded in its slot only.
            written_locations.extend(
                {
                    "component_id": component["component_id"],
                    "location_id": location.get("location_id", ""),
                    "provider": location.get("provider", "s3"),
                    "uri": location.get("uri", ""),
                    "content_hash": location.get("content_hash"),
                }
                for location in locations
            )
            continue
        repo.put_component(tenant_id, asset_id, rep_id, component)
        for location in locations:
            repo.put_location(tenant_id, asset_id, rep_id, component["component_id"], location)
            written_locations.append(
                {
                    "component_id": component["component_id"],
                    "location_id": location.get("location_id", ""),
                    "provider": location.get("provider", "s3"),
                    "uri": location.get("uri", ""),
                    "content_hash": location.get("content_hash"),
                }
            )
        # A location id derives from (component, provider, URI), so a RE-RENDER to a new
        # content-addressed key derives a NEW id and would leave the previous row beside it —
        # the live subtree then carries one location per render with nothing saying which holds
        # the component's bytes. Prior URIs are already preserved: supersede snapshots
        # `component_locations` before this upsert. A retry re-derives the same id and prunes
        # nothing.
        prune = getattr(repo, "prune_component_locations", None)
        if prune is not None:
            prune(
                tenant_id,
                asset_id,
                rep_id,
                component["component_id"],
                [loc["location_id"] for loc in locations],
            )

    run_id = req.produced_by.pipeline_run_id if req.produced_by else None
    if overtaken:
        # The live rows were NOT repointed (the newer render stays current); the slot
        # names the bytes this render wrote, from the locations the producer sent.
        _write_derivative_slot(
            repo,
            tenant_id=tenant_id,
            asset_id=asset_id,
            rep_id=rep_id,
            source_version_id=source_version_id,
            rep={
                "content_hash": incoming_hash,
                "size_bytes": derived_size,
                "technical": req.technical,
            },
            components=[
                {k: v for k, v in c.items() if k in _SLOT_COMPONENT_FIELDS} for c, _ in built
            ],
            locations=[
                {
                    **{k: v for k, v in loc.items() if k in _SLOT_LOCATION_FIELDS},
                    "component_id": c["component_id"],
                }
                for c, locs in built
                for loc in locs
            ],
            run_id=run_id,
        )
    else:
        # The current version's row names the bytes the live rows now describe.
        refresh_current_version_content(repo, tenant_id=tenant_id, asset_id=asset_id, rep_id=rep_id)
        if source_version_id is not None:
            live = repo.get_representation_subtree(tenant_id, asset_id, rep_id)
            _write_derivative_slot(
                repo,
                tenant_id=tenant_id,
                asset_id=asset_id,
                rep_id=rep_id,
                source_version_id=source_version_id,
                rep={
                    "content_hash": incoming_hash,
                    "size_bytes": derived_size,
                    "technical": req.technical,
                },
                components=[
                    {k: v for k, v in r.items() if k in _SLOT_COMPONENT_FIELDS}
                    for r in live
                    if r.get("entity_type") == "component"
                ],
                locations=[
                    {k: v for k, v in r.items() if k in _SLOT_LOCATION_FIELDS}
                    for r in live
                    if r.get("entity_type") == "location"
                    and r.get("storage_status") != "superseded"
                ],
                run_id=run_id,
            )

    if existing is not None and superseded_from is None and existing.get("size_bytes") is None:
        _record_missing_size(
            repo,
            tenant_id=tenant_id,
            asset_id=asset_id,
            rep_id=rep_id,
            structure=structure,
            derived_size=derived_size,
        )
    return {
        "asset_id": asset_id,
        "representation_id": rep_id,
        "components": components,
        "locations": written_locations,
        # The representation's current version after this call, for RepresentationRegistered.
        "version_id": version_id,
        "created": existing is None,
        # Set only when this call bumped the version, so a caller can tell "registered",
        # "nothing to do" and "superseded" apart. The route publishes
        # RepresentationSuperseded on the strength of it.
        "superseded_from": superseded_from,
        # The render was for an older source version than the derivative serves:
        # kept in its slot, nothing current changed, no event.
        "overtaken": overtaken,
        "source_version_id": source_version_id,
        # The hash now recorded for this representation, so the caller can put it on the
        # event without recomputing the digest it just derived.
        "content_hash": incoming_hash,
    }
