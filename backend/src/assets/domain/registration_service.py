"""Mint a four-axis Asset on the new-asset decision (an unknown uri)."""

from __future__ import annotations

from domain.asset_identifiers import registration_identifiers
from domain.base_metadata import BASE_NAMESPACE
from domain.generation_origin import (
    generated_by_from_object_tags,
)
from domain.provenance_declarations import (
    connector_stamp,
    consume_declaration,
    registration_stamp,
)
from domain.purposes import DEFAULT_INGEST_PURPOSES
from domain.register_request import RegisterAssetRequest
from domain.registration import location_version_fields
from domain.representation import RepresentationStructure
from domain.representation_request import (
    ComponentIn,
    LocationIn,
    RegisterRepresentationRequest,
    location_fields,
)
from domain.roles import (
    PRIMARY_SLOT_ORDER,
    ComponentSlot,
    Role,
    RoleError,
    component_id_for,
    location_id_for,
)
from domain.source_location import source_ref_of
from domain.upload_origin import original_name_from_object_tags
from domain.versions import (
    first_version,
    record_history_version,
    refresh_version_summary,
    version_summary,
)

from shared_utilities import new_id, new_sortable_id
from shared_utilities.time_utils import utc_iso

_GROUPING_TO_STRUCTURE = {
    "standalone": "single_file",
    "package_root": "multi_track_package",
    "package_member": "multi_track_package",
    "sequence_member": "frame_sequence",
    "stream_manifest": "segmented_stream",
    "stream_segment": "segmented_stream",
}

#: Which component slot an intake grouping lands in. A package MEMBER is a track, so
#: its slot is derived from the essence kind rather than fixed here — see
#: :func:`intake_role`.
_GROUPING_TO_SLOT = {
    "standalone": "primary",
    "package_root": "manifest",
    "sequence_member": "frames",
    "stream_manifest": "manifest",
    "stream_segment": "variant",
}

#: media_type -> the track slot a package member occupies.
_MEDIA_TYPE_TO_SLOT = {"video": "video", "audio": "audio"}


def _location_in(loc) -> LocationIn:
    """The registration's storage location as a component Location, still resolved."""
    location = LocationIn(
        root_id=loc.root_id,
        key=loc.key,
        object_version_id=loc.object_version_id,
        storage_class=loc.storage_class,
    )
    location.bind(loc.resolved)
    return location


def intake_role(grouping: str, media_type: str) -> str:
    """The component role for one landed object, from what intake actually knows.

    A package member's slot comes from its essence kind because that is the only thing
    a connector can tell from one file in isolation; anything it cannot classify lands
    in ``data`` rather than being asserted as a track it may not be.
    """
    slot = _GROUPING_TO_SLOT.get(grouping)
    if slot is not None:
        return slot
    if grouping == "package_member":
        return _MEDIA_TYPE_TO_SLOT.get(media_type, "data")
    return "primary"


def _coerce_solitary_to_single_file(structure: str, role: str) -> tuple[str, str]:
    """Force a lone landed object to ``single_file``/``primary`` when its structure
    would otherwise be unresolvable.

    The single-object mint path creates exactly one component. A package/stream
    structure resolves its "primary" entry point to a manifest component
    (:data:`PRIMARY_SLOT_ORDER`); a lone component that is not that manifest slot
    can never be resolved with ``components="primary"`` and would fail every
    downstream node with ``ASSET_RESOLVE_AMBIGUOUS``. Since a solitary object has
    no package siblings, ``single_file`` is the correct — and resolvable —
    classification.

    Returns the (possibly coerced) ``(structure, role)``. A structure that is
    already resolvable for its single component (``single_file``, or a
    frame/sprite/project structure whose lone component IS its entry slot) is
    returned unchanged.
    """
    struct = RepresentationStructure(structure)
    if struct is RepresentationStructure.SINGLE_FILE:
        return structure, role
    entry_slots = PRIMARY_SLOT_ORDER.get(struct, ())
    # Resolvable iff the lone component's own slot is the structure's entry point.
    try:
        component_slot = Role.parse(role).slot
    except RoleError:
        component_slot = None
    if component_slot is not None and component_slot in entry_slots:
        return structure, role
    return "single_file", ComponentSlot.PRIMARY.value


def parse_derived_from(value: str) -> dict:
    """'{assetId}/{repId}' -> ``{assetId, representationId}``; '{repId}' -> ``{representationId}``
    (the wire shape ``DerivedFromIn`` validates)."""
    if "/" in value:
        a, r = value.split("/", 1)
        return {"assetId": a, "representationId": r}
    return {"representationId": value}


def asset_request_to_representation(
    req: RegisterAssetRequest, *, purposes: list[str], derived_from: dict | None = None
) -> RegisterRepresentationRequest:
    """Map a connector RegisterAssetRequest's landed object to an additive representation registration."""
    structure = _GROUPING_TO_STRUCTURE.get(req.classification.grouping, "single_file")
    role = intake_role(req.classification.grouping, req.classification.media_type)
    # Same single-object invariant as register_new_asset: this maps ONE landed
    # object to ONE component, so a package/stream structure with a lone
    # non-manifest component would be unresolvable. Coerce to single_file.
    structure, role = _coerce_solitary_to_single_file(structure, role)
    return RegisterRepresentationRequest(
        purposes=purposes,
        structure=structure,
        technical={"format": req.classification.format},
        size_bytes=req.size,
        derived_from=derived_from,
        # Forwarded, not dropped: the DERIVATIVE / additive decision paths are how a
        # pipeline-produced proxy actually lands, so discarding provenance here made
        # exactly the run-produced representations unattributable to their run.
        produced_by=req.produced_by,
        components=[
            ComponentIn(
                kind=req.classification.media_type,
                role=role,
                content_hash=(req.checksum.value if req.checksum else None),
                checksum_algorithm=(req.checksum.algorithm if req.checksum else "CRC64NVME"),
                format=req.classification.format,
                # The landed object IS this component's essence, so the intake size is
                # the component's size. Carrying it here is what lets the
                # representation total stay derived rather than stored-once-and-stale.
                size_bytes=req.size,
                locations=[_location_in(req.storage_location)],
            )
        ],
    )


def register_new_asset(
    repo,
    *,
    tenant_id: str,
    req: RegisterAssetRequest,
    user_id: str,
    claim_content: bool = True,
    connector_type: str | None = None,
    source_facts: dict | None = None,
) -> dict:
    asset_id = new_sortable_id()
    rep_id = f"rep-{new_id()[:8]}"
    now = utc_iso()
    structure = _GROUPING_TO_STRUCTURE.get(req.classification.grouping, "single_file")
    role = intake_role(req.classification.grouping, req.classification.media_type)
    # Single-object mint invariant: this path registers exactly ONE component at
    # ONE location, so there is no package here to be a member of. If the grouping
    # hint nonetheless resolved to a package/stream structure whose entry point is
    # a manifest (e.g. multi_track_package), a lone non-manifest component makes a
    # representation that can NEVER resolve with components="primary" — primary_role
    # finds no manifest, resolve returns "ambiguous", and every downstream node
    # fails with ASSET_RESOLVE_AMBIGUOUS. That is exactly how a normal OP-1a MXF
    # master got wedged when a truncated head+tail probe missed its essence and the
    # classifier flagged it a package member. A solitary object is a single_file;
    # coerce it so the record is resolvable regardless of what the probe saw.
    structure, role = _coerce_solitary_to_single_file(structure, role)
    # Derived, not minted: the same object re-registering under the same representation
    # re-derives the same component and location ids, so a retried intake is an upsert
    # rather than a duplicate track pointing at the same bytes.
    comp_id = component_id_for(rep_id, role)
    loc_id = location_id_for(comp_id, req.storage_location.provider, req.storage_location.uri)
    # Real storage class observed by the intake adapter (HeadObject). Single location at
    # create, so the asset effective_storage_class == this location's class.
    storage_class = req.storage_location.storage_class or "STANDARD"

    # A connector-ingested original is always `source_original`.
    # "master" is a quality claim connectors cannot make from one file in isolation
    # (master/proxy is relative to siblings and resolved later by the purpose+technical
    # ranking, not asserted at intake). The producer may override via the
    # medialake-representation-purpose object tag; otherwise DEFAULT_INGEST_PURPOSES
    # (["source_original"]) is used.
    declared_purpose = req.object_tags.get("medialake-representation-purpose")
    purposes = [declared_purpose] if declared_purpose else list(DEFAULT_INGEST_PURPOSES)

    # Advisory grouping hint: a producer object tag (medialake-group-key) wins, else the
    # intake-supplied classification.groupKey. Recorded only — never auto-merged here.
    group_key = req.object_tags.get("medialake-group-key") or req.classification.group_key

    content_hash = req.checksum.value if req.checksum else None
    checksum_algorithm = req.checksum.algorithm if req.checksum else None

    # One title for the stored record AND the AssetCreated event. Connector intake
    # sends no title, so the record falls back to the object's filename; the event
    # used to re-derive from ``req.title`` alone and carried "" — every consumer
    # (the graph's Asset vertex name) then rendered connector assets as "Untitled".
    # A browser upload's key is a sanitized copy of its name; the uploader's own
    # name rides as the ``medialake-original-name`` tag and wins over the key.
    title = (
        req.title
        or original_name_from_object_tags(req.object_tags)
        or req.storage_location.uri.rsplit("/", 1)[-1]
    )

    # Minted from the first part of an in-progress multipart upload: the object does
    # not exist yet, so the Location is ``receiving`` (unfetchable — resolve skips it)
    # until the completion registration finalizes it.
    storage_status = "receiving" if req.upload_status == "in_progress" else "available"

    core = {
        "asset_id": asset_id,
        "tenant_id": tenant_id,
        "asset_type": req.classification.media_type,
        "title": title,
        "status": "active",
        "connector_id": req.connector_id,
        "projects": req.projects,
        # Producer-stamped S3 object tags (key->value) are the asset's source_tags;
        # editorial label tags (list[str]) are descriptive.base metadata.
        "source_tags": req.object_tags,
        "group_key": group_key,
        "compliance_status": "unvalidated",
        "validation_errors": [],
        "effective_storage_class": storage_class,
        "effective_storage_status": storage_status,
        # The file whose tags are the asset's global metadata: the one registered with it.
        "source_representation_id": rep_id,
        "created_at": now,
        "created_by": user_id,
        "updated_at": now,
        "updated_by": user_id,
    }
    # A live-source asset names the source it plays (``sourceRef``) on its core, so a
    # reader — the media Lambda asking "which source of which connector?" — gets it
    # from the asset read without walking the tree.
    source_ref = source_ref_of(
        req.storage_location.provider, req.storage_location.uri, req.storage_location.locator
    )
    if source_ref:
        core["source_ref"] = source_ref
        # The registering connector's type (its role's ``ConnectorType`` tag), so a
        # purge or a live-source node can tell which kind of connector owns it.
        if connector_type:
            core["connector_type"] = connector_type
    if source_facts:
        # Where the bytes were copied from (``domain.source_facts``): the one connector
        # that may later report facts about this asset.
        core["source_facts"] = dict(source_facts)
    if req.tags:
        # The first descriptive.base value, as a flat mirror value: its first edit
        # materializes it as version 1 (metadata_service._materialize_flat_namespace).
        core["metadata"] = {BASE_NAMESPACE: {"tags": list(req.tags)}}
    representation = {
        "representation_id": rep_id,
        "asset_id": asset_id,
        "purposes": purposes,
        "structure": structure,
        "technical": {"format": req.classification.format},
        "size_bytes": req.size,
        "status": "active",
        "group_key": group_key,
        "produced_by": {"kind": f"{req.source}_run"},
    }
    # A model produced this, and the object tags say which. ``produced_by`` stays
    # ``connector_run`` because that is what registered it; ``generated_by`` names
    # what MADE it. Without this the run-graph answered "a connector ingested this"
    # for media a model generated, which is true and useless.
    generated_by = generated_by_from_object_tags(req.object_tags)
    if generated_by:
        representation["generated_by"] = generated_by
    # The ONE provenance stamp (contract `provenance`). When the writer of these
    # bytes declared one for this URI (the Models service does, before it copies a
    # saved generation into intake), that is the stamp: names as written, the
    # prompt, the parameters, the user who saved it. Otherwise a connector
    # registered it and the object tags are all the evidence there is.
    representation["provenance"], declared = registration_stamp(
        repo, tenant_id=tenant_id, req=req, written_at=now
    )
    component = {
        "component_id": comp_id,
        "kind": req.classification.media_type,
        "role": role,
        "layout": "single",
        "content_hash": content_hash,
        "checksum_algorithm": checksum_algorithm,
        "format": req.classification.format,
        # The landed object is this component's essence, so the intake size is the
        # component's size — which is what keeps the representation total derivable.
        "size_bytes": req.size,
        # The ingesting connector, stamped for dedup scope determination. Cross-connector
        # merge is forbidden, so a component's Locations are all same-connector — this is an exact
        # proxy for the matched Location's connector when selecting a canonical by-checksum.
        "connector_id": req.connector_id,
    }
    location = {
        "location_id": loc_id,
        "component_id": comp_id,
        **location_fields(req.storage_location),
        "content_hash": content_hash,
        "storage_class": storage_class,
        "storage_status": storage_status,
        "connector_id": req.connector_id,
        # The S3 object version these bytes are.
        **location_version_fields(
            # Imported older versions are known to this location too, so an event for
            # one of them (a redelivery, its removal) is recognised.
            {"known_object_version_ids": [h.object_version_id for h in req.history]}
            if req.history
            else None,
            object_version_id=req.storage_location.object_version_id,
            sequencer=getattr(req, "sequencer", None),
            # What the next hashless version of this uri is compared against.
            e_tag=getattr(req, "e_tag", None),
            native_checksums=[c.model_dump() for c in getattr(req, "native_checksums", None) or []]
            or None,
        ),
    }
    if req.upload_id:
        # Traceability back to the multipart upload that produced (or is producing)
        # these bytes. Not part of identity — the storage_uri is.
        location["upload_id"] = req.upload_id

    # The representation's first version: its own row, ordered by when the object was
    # written, named by META.
    produced_by = req.produced_by.model_dump(exclude_none=True) if req.produced_by else None
    version = first_version(
        tenant_id=tenant_id,
        asset_id=asset_id,
        representation=representation,
        components=[{k: v for k, v in component.items() if k in _VERSION_COMPONENT_FIELDS}],
        locations=[
            {k: v for k, v in location.items() if k in _VERSION_LOCATION_FIELDS and v is not None}
        ],
        object_modified_at=getattr(req, "object_modified_at", None),
        sequencer=getattr(req, "sequencer", None),
        produced_by=produced_by,
    )
    representation["current_version_id"] = version["version_id"]
    # The version set is this one row: written with it, so the collapsed card shows
    # "v1" on first paint (later changes move ``versions_rev``).
    representation["versions_rev"] = 1
    representation["version_summary"] = version_summary([version], version["version_id"], 1)
    # Mint the whole four-axis tree + the LOCPTR identity pointer in a single
    # all-or-nothing TransactWriteItems (conditional on attribute_not_exists(LOCPTR)).
    # A concurrent same-uri mint raises LocptrConflict for the caller to resolve.
    repo.mint_asset_atomic(
        tenant_id,
        asset_id,
        core=core,
        representation=representation,
        component=component,
        location=location,
        provider=req.storage_location.provider,
        uri=req.storage_location.uri,
        claim_content=claim_content,
        version_row=version,
        # How an EDL, a camera report or an NLE names the original: its
        # basename and its clip name, committed with the asset.
        identifiers=registration_identifiers(req.storage_location.uri),
    )
    if declared:
        consume_declaration(repo, tenant_id=tenant_id, req=req)
    imported = record_imported_history(
        repo,
        tenant_id=tenant_id,
        asset_id=asset_id,
        representation=representation,
        component=component,
        location=location,
        history=req.history,
    )
    return {
        "asset_id": asset_id,
        "representation_id": rep_id,
        "component_id": comp_id,
        "location_id": loc_id,
        "purposes": purposes,
        "origin": f"{req.source}_run",
        # The persisted display title, so AssetCreated carries the same value.
        "title": title,
        # Returned so the caller can publish a contract-complete
        # RepresentationRegistered (structure + version + components are required
        # or defined by the schema). Every value is already computed above, so the
        # alternative was the event omitting facts this function had in hand.
        "structure": structure,
        "size_bytes": req.size,
        "version_id": version["version_id"],
        "history_versions": len(imported),
        # Present only when the object tags name a model job. The caller puts it on
        # RepresentationRegistered so the lineage projector can name the model that
        # made the media, which no other event carries.
        "generated_by": generated_by,
        "provenance": representation["provenance"],
        "components": [
            {
                "component_id": comp_id,
                "kind": component["kind"],
                "format": component["format"],
            }
        ],
    }


def derived_source_rendition_tree(
    req: RegisterAssetRequest,
    *,
    tenant_id: str,
    asset_id: str,
    asset_type: str,
    derived_range: dict | None,
    connector_id: str,
    now_iso: str,
) -> tuple[dict, dict, dict, dict]:
    """The rows an existing derived asset gains when its OWN store Source is attached.

    The derived asset's one rendition: its external id is the locator's
    ``flowId`` (the derived Source's own root flow; the origin rendition is on the
    ``DERIVED_FROM`` edge), ``source/original`` + ``proxy/viewing`` (decision 8),
    ``produced_by {kind: derived_source}``, the connector stamp as its provenance, one
    component, and the identity location (``identity: true``) that the ``LOCPTR`` names.
    No checksum and no size: a source names no object. Returns ``(representation,
    component, location, summary)``; ``summary`` is the core's ``source_renditions``,
    without ``provider`` or ``observed_at_ms`` (the first renditions snapshot sets them).

    Raises ``ValueError`` when the locator names no ``flowId``.
    """
    from domain.source_renditions import (
        PRODUCED_BY_DERIVED_SOURCE,
        PROXY_VIEWING,
        RENDITION_STRUCTURE,
        SOURCE_ORIGINAL,
        STATE_STOPPED,
        rendition_component_id,
        rendition_representation_id,
        rendition_role,
    )

    loc_req = req.storage_location
    flow_id = (loc_req.locator or {}).get("flowId")
    if not isinstance(flow_id, str) or not flow_id.strip():
        raise ValueError("storageLocation.locator.flowId names the derived Source's own flow")
    rep_id = rendition_representation_id(tenant_id, asset_id, flow_id)
    kind = asset_type if asset_type in ("video", "audio") else "video"
    comp_id = rendition_component_id(rep_id, kind, flow_id)
    loc_id = location_id_for(comp_id, loc_req.provider, loc_req.uri)
    nested: dict = {
        "external_id": flow_id,
        "state": STATE_STOPPED,
        "observed_at": now_iso,
        "playing": True,
        "playback_ref": flow_id,
    }
    if derived_range and derived_range.get("start") is not None:
        nested["timerange"] = {
            "start": str(derived_range["start"]),
            "end": str(derived_range["end"]),
        }
    representation = {
        "representation_id": rep_id,
        "asset_id": asset_id,
        "purposes": [SOURCE_ORIGINAL, PROXY_VIEWING],
        "structure": RENDITION_STRUCTURE,
        "technical": {"format": None},
        "version": 1,
        "status": "active",
        "connector_id": connector_id,
        "produced_by": {"kind": PRODUCED_BY_DERIVED_SOURCE, "connector_id": connector_id},
        "provenance": connector_stamp(req, written_at=now_iso),
        "source_rendition": nested,
        "updated_at": now_iso,
    }
    component = {
        "component_id": comp_id,
        "kind": kind,
        "role": rendition_role(kind, flow_id),
        "layout": "single",
        "status": "active",
        "connector_id": connector_id,
        "source_rendition": {"external_id": flow_id},
        "updated_at": now_iso,
    }
    location = {
        "location_id": loc_id,
        "component_id": comp_id,
        "provider": loc_req.provider,
        "uri": loc_req.uri,
        "locator": loc_req.locator,
        "identity": True,
        "storage_class": "STANDARD",
        "storage_status": "available",
        "connector_id": connector_id,
        "updated_at": now_iso,
    }
    summary = {
        "revision": 1,
        "observed_at": now_iso,
        "written_at": now_iso,
        "connector_id": connector_id,
        "playing_external_id": flow_id,
        "playing_representation_id": rep_id,
        "identity_representation_id": rep_id,
        "representation_count": 1,
        "removed_count": 0,
    }
    return representation, component, location, summary


_VERSION_COMPONENT_FIELDS = frozenset(
    {"component_id", "role", "kind", "format", "content_hash", "checksum_algorithm", "size_bytes"}
)
_VERSION_LOCATION_FIELDS = frozenset(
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


def record_imported_history(
    repo,
    *,
    tenant_id: str,
    asset_id: str,
    representation: dict,
    component: dict,
    location: dict,
    history,
) -> list[str]:
    """One version row per imported older object version, each slotted by
    its modified time behind the versions newer than it, never current. Returns the
    version ids written (an object version already recorded is skipped)."""
    written: list[str] = []
    for older in history or []:
        row = record_history_version(
            repo,
            tenant_id=tenant_id,
            asset_id=asset_id,
            rep_id=representation["representation_id"],
            representation=representation,
            component=component,
            location=location,
            object_version_id=older.object_version_id,
            object_modified_at=older.last_modified,
            size=older.size,
            imported=True,
            refresh=False,
        )
        if row:
            written.append(row["version_id"])
    if written:
        refresh_version_summary(
            repo,
            tenant_id=tenant_id,
            asset_id=asset_id,
            rep_id=representation["representation_id"],
        )
    return written
