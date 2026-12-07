"""Resolver orchestration: rank -> authorize -> describe components -> (optionally) sign.

Order matters. Ranking runs over the ordered ``accepts`` list, authorization runs on
the winner (one chokepoint, not per component), and only then are locations read and
URLs minted. There is no upward substitution at any step: an entitled-but-unavailable
representation returns a decision saying so, never a different representation.

Decisions returned to the route (which maps them to HTTP):

``resolved``      -> 200
``no_match``      -> 404 REPRESENTATION_UNAVAILABLE (carries ``reason``)
``archived``      -> 409 ASSET_RESOLVE_ARCHIVED — the bytes exist but are cold.
                     Distinct from ``no_match`` because the fix is a restore, not a
                     re-ingest, and a caller that cannot tell them apart cannot
                     choose. Restore-and-wait is a later phase; for now this is a
                     terminal refusal rather than a silent empty result.
``ambiguous``     -> 409 ASSET_RESOLVE_AMBIGUOUS — multiple components and no
                     entry point, asked for one. Ask for ``components="all"``.
``out_of_range``  -> 404 ASSET_RESOLVE_FRAME_OUT_OF_RANGE (frame resolve only)
``denied``        -> 403
"""

from __future__ import annotations

import time

from domain.media_delivery import MEDIA_DOMAIN_ENV, MEDIA_DOMAIN_SSM_ENV, delivery_for
from domain.media_timeline import COMPLETE, liveness
from domain.purposes import SOURCE_ORIGINAL
from domain.representation import RepresentationStructure
from domain.resolve_authz import authorize_resolution
from domain.resolve_request import ComponentsMode, ResolveFrameRequest, ResolveRequest
from domain.resolver import rank_representations
from domain.roles import ComponentSlot, Role, RoleError, primary_role
from domain.source_location import is_source_location
from domain.source_playback import DELIVERY_TAMS, playback_descriptor
from domain.source_renditions import entry_component, is_rendition, source_renditions_playable
from domain.storage_tier import classify_location

from shared_utilities.config_utils import resolve_env_or_ssm
from shared_utilities.s3_utils import generate_presigned_url
from shared_utilities.time_utils import utc_iso

#: Storage statuses under which the Location still points at bytes S3 holds. Anything
#: else (deleted, delete marker, superseded) is absent, whatever its class says.
_PRESENT_STATUSES = frozenset(
    {"available", "restore_initiated", "restore_completed", "restore_expired"}
)
#: Statuses under which a source location (no object, no storage class) plays.
_USABLE_STATUSES = frozenset({"available", "restore_completed"})
#: Registered from the first part of an in-progress multipart upload: not fetchable as
#: an object yet. Resolvable only for a caller that opts in (``allowReceiving``).
_RECEIVING = "receiving"

_SEQUENCE_STRUCTURES = frozenset(
    {RepresentationStructure.FRAME_SEQUENCE, RepresentationStructure.SPRITE_INDEX}
)


def _media_domain() -> str:
    """Resolve the CloudFront media domain (direct env var, else SSM path env var).

    Read at runtime: the value is published to SSM by UIStack, which deploys after the
    Asset Service, and is absent entirely when the /media plane is not configured — in
    which case managed Locations degrade to an S3 presign. Resolving here rather than
    baking a deploy-time value into the Lambda env is what keeps this stack deployable
    on a fresh account.
    """
    return resolve_env_or_ssm(MEDIA_DOMAIN_ENV, MEDIA_DOMAIN_SSM_ENV)


def _strip(row: dict) -> dict:
    return {k: v for k, v in row.items() if k not in ("PK", "SK", "GSI1PK", "GSI1SK")}


def _role_of(component: dict, structure: RepresentationStructure) -> Role:
    """The component's role, deriving the only legal one for a single file.

    A ``single_file`` representation has exactly one legal slot, so reading a
    role-less component as ``primary`` is a derivation from the structure, not a
    guess about intent — there is nothing else it could be. Any other structure has
    real choices, so a missing role there is a data error and says so.
    """
    stored = component.get("role")
    if stored:
        return Role.parse(stored)
    if structure is RepresentationStructure.SINGLE_FILE:
        return Role(ComponentSlot.PRIMARY)
    raise RoleError(
        f"component {component.get('component_id')!r} on a {structure.value} "
        "representation has no role; only single_file may omit one"
    )


def _describe_component(
    component: dict,
    locations: list[dict],
    *,
    structure: RepresentationStructure,
    purpose: str,
    sign: bool,
    allow_receiving: bool = False,
) -> dict:
    """Build one component's response entry, including its usability.

    ``uri`` is always present; ``signedUrl``/``delivery`` only when signing was asked
    for. A caller taking an inventory gets everything it needs to decide WHICH
    components to fetch without paying to mint a URL for each — and without holding
    URLs whose expiry it does not control.
    """
    described = _strip(component)
    described["role"] = str(_role_of(component, structure))

    # The asset's identity location first: a rendition's entry component also holds its
    # rendition location, and the identity form is what the intake reported.
    locations = sorted(locations, key=lambda loc: not loc.get("identity"))
    # Readability comes from the one classification every reader shares (storage
    # class + status + Intelligent-Tiering access tier + restore expiry), not from the
    # status alone: a file a lifecycle rule moved to Glacier keeps ``available`` and
    # must still read as archived, and a restored copy past its expiry is offline again.
    now = utc_iso()
    present = [loc for loc in locations if loc.get("storage_status") in _PRESENT_STATUSES]
    usable = next((loc for loc in present if classify_location(loc, now_iso=now).readable), None)
    cold = next((loc for loc in present if loc is not usable), None) if usable is None else None
    receiving = (
        next((loc for loc in locations if loc.get("storage_status") == _RECEIVING), None)
        if allow_receiving
        else None
    )
    chosen = usable or cold or receiving

    if chosen is None:
        described["availability"] = "absent"
        described["location"] = None
        return described

    if usable is not None:
        described["availability"] = "immediate"
    elif cold is not None:
        described["availability"] = "archived"
    else:
        # Only for a caller that asked (constraints.allowReceiving): the object is still
        # being uploaded, so there is nothing to sign. The caller reads the arrived
        # parts itself (S3 GetPart) with the upload id recorded at registration.
        described["availability"] = "receiving"
    location = {
        "uri": chosen.get("uri"),
        "storage_class": chosen.get("storage_class"),
        "storage_status": chosen.get("storage_status"),
        "storage_tier": classify_location(chosen, now_iso=now).storage_tier.value,
    }
    if receiving is not None and chosen is receiving and chosen.get("upload_id"):
        location["upload_id"] = chosen.get("upload_id")
    if chosen.get("object_version_id"):
        # The object version this location's bytes are; the signed URL targets it.
        location["object_version_id"] = chosen["object_version_id"]
    if is_source_location(chosen):
        # A source has no object to presign (``delivery_for`` would sign a bucket named
        # ``source:``). It plays as TAMS from the read surface the response's
        # ``playback`` descriptor names; ``delivery`` says so.
        location["provider"] = chosen.get("provider")
        if usable is not None:
            location["delivery"] = DELIVERY_TAMS
        described["location"] = location
        return described
    if sign and usable is not None:
        url, delivery = delivery_for(
            chosen,
            purpose=purpose,
            presigner=generate_presigned_url,
            media_domain=_media_domain(),
        )
        location["signed_url"] = url
        location["delivery"] = delivery
    described["location"] = location
    return described


def _select_exact_generation(
    repo, tenant_id: str, asset_id: str, constraints: dict
) -> tuple[list[dict], dict | None]:
    """Select an explicitly pinned representation generation when requested."""
    rep_id = constraints.get("representationId") or constraints.get("representation_id")
    version_id = constraints.get("representationVersionId") or constraints.get("versionId")
    if not rep_id:
        return repo.list_representations(tenant_id, asset_id), None

    current = repo.get_representation(tenant_id, asset_id, str(rep_id))
    if current is None:
        return [], None
    if not version_id:
        return [current], None
    if current.get("current_version_id") == str(version_id):
        return [current], None
    snapshot = repo.get_representation_version(tenant_id, asset_id, str(rep_id), str(version_id))
    return ([snapshot], snapshot) if snapshot is not None else ([], None)


def _snapshot_subtree(
    repo, tenant_id: str, asset_id: str, rep_id: str, snapshot: dict
) -> list[dict]:
    """Rehydrate component/location rows captured in an immutable version snapshot."""
    live_rows = repo.get_representation_subtree(tenant_id, asset_id, rep_id)
    captured_locations = snapshot.get("component_locations") or []
    component_ids = {
        str(row.get("component_id"))
        for row in captured_locations
        if isinstance(row, dict) and row.get("component_id")
    }
    captured_components = snapshot.get("components") or []
    if not captured_components:
        captured_components = [
            row
            for row in live_rows
            if row.get("entity_type") == "component"
            and str(row.get("component_id")) in component_ids
        ]
    components = [
        {**row, "entity_type": "component"}
        for row in captured_components
        if isinstance(row, dict) and row.get("component_id")
    ]
    locations = [
        {
            **row,
            "entity_type": "location",
            "storage_class": row.get("storage_class", "STANDARD"),
            "storage_status": row.get("storage_status", "available"),
        }
        for row in captured_locations
        if isinstance(row, dict) and row.get("component_id") and row.get("uri")
    ]
    return [*components, *locations]


def _source_version_of(rep: dict) -> str | None:
    raw = (rep.get("freshness") or {}).get("source_version_id")
    return str(raw) if raw else None


def _apply_source_pin(
    repo, tenant_id: str, asset_id: str, winner: dict, pin: dict
) -> tuple[dict, dict | None, bool]:
    """The generation of ``winner`` that belongs to the pinned source version.

    ``pin`` is ``{representationId, versionId}``: the source version a run was started
    for.

    * The winner IS the pinned representation: that exact version (current, or its
      row).
    * The winner is derived from it: the current derived render when it was made from
      the pinned version (or records no source version), else the derivative's SLOT
      for that source version. No slot: the current one, reported
      ``source_pin_matched: false``.

    Returns ``(winner, pinned_snapshot, matched)``; ``pinned_snapshot`` carries the
    ``components`` / ``component_locations`` the resolve serves from.
    """
    pinned_rep = str(pin.get("representationId") or "")
    pinned_version = str(pin.get("versionId") or pin.get("version_id") or "")
    if not pinned_version:
        return winner, None, False
    rep_id = winner["representation_id"]
    if rep_id == pinned_rep:
        if winner.get("current_version_id") == pinned_version:
            return winner, None, True
        snapshot = repo.get_representation_version(tenant_id, asset_id, rep_id, pinned_version)
        return (snapshot, snapshot, True) if snapshot is not None else (winner, None, False)
    if (winner.get("derived_from") or {}).get("representation_id") != pinned_rep:
        return winner, None, False
    current_source = _source_version_of(winner)
    if current_source in (None, pinned_version):
        return winner, None, current_source == pinned_version
    slot = next(
        (
            s
            for s in repo.list_derivative_slots(tenant_id, asset_id, rep_id)
            if s.get("source_version_id") == pinned_version
        ),
        None,
    )
    if slot is None:
        return winner, None, False
    pinned = {
        **winner,
        **{
            k: v
            for k, v in slot.items()
            if k in ("components", "component_locations", "content_hash", "size_bytes", "technical")
        },
    }
    return pinned, pinned, True


def resolve(repo, *, tenant_id: str, asset_id: str, req: ResolveRequest, ctx) -> dict:
    """Resolve one asset to one representation and one-or-all of its components.

    ``constraints.sourcePin`` (``{representationId, versionId}``) reads the generation
    that belongs to a pinned source version; see :func:`_apply_source_pin`.
    """
    candidates, pinned_snapshot = _select_exact_generation(
        repo, tenant_id, asset_id, req.constraints
    )
    # The core is read only when a rendition competes: while the source is live its
    # store media wins a purpose, once complete the managed file does. A
    # ``stalled`` source has not ended, so it still prefers its store media.
    core = None
    prefer_renditions = False
    if any(is_rendition(rep) for rep in candidates):
        core = repo.find_meta_core(tenant_id, asset_id)
        timeline = (core or {}).get("media_timeline")
        prefer_renditions = not timeline or liveness(timeline, now_iso=utc_iso()) != COMPLETE
    match = rank_representations(
        candidates,
        accepts=req.accepts,
        constraints=req.constraints,
        prefer_renditions=prefer_renditions,
    )
    if match is None:
        derived = _derived_source_playback(repo, tenant_id, asset_id, req)
        if derived is not None:
            return derived
        return {"decision": "no_match", "reason": "absent", "purpose_requested": list(req.accepts)}

    winner = match.representation
    rep_id = winner["representation_id"]
    purpose = str(match.purpose)
    source_pin = req.constraints.get("sourcePin")
    pin_matched: bool | None = None
    if isinstance(source_pin, dict) and pinned_snapshot is None:
        winner, pinned_snapshot, pin_matched = _apply_source_pin(
            repo, tenant_id, asset_id, winner, source_pin
        )

    if not authorize_resolution(ctx, winner, action="asset:resolve"):
        return {"decision": "denied", "representation_id": rep_id}

    rows = (
        _snapshot_subtree(repo, tenant_id, asset_id, rep_id, pinned_snapshot)
        if pinned_snapshot is not None
        else repo.get_representation_subtree(tenant_id, asset_id, rep_id)
    )
    components = [r for r in rows if r.get("entity_type") == "component"]
    locations = [r for r in rows if r.get("entity_type") == "location"]
    if not components:
        return {"decision": "no_match", "reason": "absent", "representation_id": rep_id}

    structure = RepresentationStructure(winner.get("structure", "single_file"))
    roles = {c["component_id"]: _role_of(c, structure) for c in components}
    if is_rendition(winner):
        # A rendition has no manifest slot: its entry is the component named like it,
        # else the first video, else the first (``domain.source_renditions``).
        external_id = str((winner.get("source_rendition") or {}).get("external_id") or "")
        entry = entry_component(external_id, components)
        primary_id = None if entry is None else entry["component_id"]
    else:
        entry_role = primary_role(structure, list(roles.values()))
        primary_id = next((cid for cid, role in roles.items() if role == entry_role), None)

    if req.components is ComponentsMode.PRIMARY:
        # One component was asked for and the structure offers no entry point: refuse
        # rather than return an arbitrary track. Returning components[0] here is how a
        # multi-track package came back as "the audio" on one call and "the video" on
        # the next, because component rows arrive in component-id order.
        if primary_id is None:
            return {"decision": "ambiguous", "representation_id": rep_id, "purpose": purpose}
        selected = [c for c in components if c["component_id"] == primary_id]
    else:
        selected = components

    described = [
        _describe_component(
            component,
            [loc for loc in locations if loc.get("component_id") == component["component_id"]],
            structure=structure,
            purpose=purpose,
            sign=req.sign,
            allow_receiving=bool(
                req.constraints.get("allowReceiving") or req.constraints.get("allow_receiving")
            ),
        )
        for component in selected
    ]

    # A caller that asked for the whole package needs the whole package. Handing back
    # six of seven tracks with no signal is the silent-degradation shape this service
    # exists to avoid, so an incomplete set is a refusal that names the component.
    unavailable = [c for c in described if c["availability"] == "absent"]
    if unavailable:
        return {
            "decision": "no_match",
            "reason": "absent",
            "representation_id": rep_id,
            "purpose": purpose,
            "unavailable_component_ids": [c["component_id"] for c in unavailable],
        }
    cold = [c for c in described if c["availability"] == "archived"]
    if cold:
        return {
            "decision": "archived",
            "representation_id": rep_id,
            "purpose": purpose,
            "archived_component_ids": [c["component_id"] for c in cold],
        }

    return {
        "decision": "resolved",
        "representation_id": rep_id,
        "purpose": purpose,
        "purpose_requested": list(req.accepts),
        "structure": structure.value,
        "primary_component_id": primary_id,
        "component_count": len(described),
        "components": described,
        "availability": (
            "receiving" if any(c["availability"] == "receiving" for c in described) else "immediate"
        ),
        # Identity of the copy that won, so a caller can PIN what it read (register a
        # derivative against exactly this version, or record it in a trigger snapshot)
        # instead of re-resolving "current" later and possibly getting a newer one.
        # content_hash falls back to the intake-era freshness hash for the same reason
        # register_representation does: for a source_original the bytes ARE the source.
        "version_id": winner.get("version_id") or winner.get("current_version_id"),
        "content_hash": winner.get("content_hash")
        or (winner.get("freshness") or {}).get("source_content_hash")
        or _single_component_hash(components),
        "derived_from": winner.get("derived_from"),
        **_source_playback(
            repo, tenant_id, asset_id, primary_id, locations, winner=winner, core=core
        ),
        **({"source_pin_matched": pin_matched} if pin_matched is not None else {}),
        **(
            {"source_version_id": _source_version_of(winner)}
            if _source_version_of(winner) is not None
            else {}
        ),
    }


def _descriptor(asset_id: str, core: dict | None, winner: dict | None = None) -> dict | None:
    """The TAMS descriptor for an asset whose core names its source, else ``None``.

    An asset whose winning representation is a rendition plays that rendition's
    ``playback_ref`` flow while the renditions gate holds (the resolve's choice and
    the player agree). That includes a derived asset once its own Source is attached
    (its ``derived_source`` rendition names the derived Source's root flow, and the core's
    ``source_ref`` is that Source); it keeps its range. Otherwise, the Source as before.
    """
    if not isinstance(core, dict) or not (core.get("source_ref") and core.get("connector_id")):
        return None
    playback_ref = None
    if (
        winner is not None
        and is_rendition(winner)
        and source_renditions_playable(core, now_epoch=time.time())
    ):
        block = winner.get("source_rendition") or {}
        playback_ref = block.get("playback_ref") or block.get("external_id")
    return playback_descriptor(
        asset_id,
        str(core["source_ref"]),
        core.get("media_timeline"),
        core.get("derivation") if core.get("source_asset_id") else None,
        playback_ref=None if playback_ref is None else str(playback_ref),
    )


def _derived_source_playback(
    repo, tenant_id: str, asset_id: str, req: ResolveRequest
) -> dict | None:
    """A derived asset with no media of its own plays its source's, over its own range.

    A range cut from a live source (``domain.derivation``) has no representation until
    it completes and a pipeline stages its media; while it is on air its bytes are the
    source's. When ``source/original`` is acceptable and the core names the source
    (``source_ref`` + ``connector_id``, copied at minting), the resolve answers the TAMS
    descriptor for THIS asset — the media Lambda reads the store and bounds the range by
    this asset — with no representation to name. Anything else is the ``no_match`` it
    always was.
    """
    if not any(str(p) == SOURCE_ORIGINAL for p in req.accepts):
        return None
    core = repo.find_meta_core(tenant_id, asset_id)
    if not isinstance(core, dict) or not core.get("source_asset_id"):
        return None
    descriptor = _descriptor(asset_id, core)
    if descriptor is None:
        return None
    return {
        "decision": "source_only",
        "purpose": SOURCE_ORIGINAL,
        "purpose_requested": list(req.accepts),
        "playback": descriptor,
    }


def _source_playback(
    repo,
    tenant_id: str,
    asset_id: str,
    primary_id: str | None,
    locations: list[dict],
    *,
    winner: dict | None = None,
    core: dict | None = None,
) -> dict:
    """``{"playback": descriptor}`` when the asset plays a source, else ``{}``.

    The core is read only for such an asset (or once, earlier, when a rendition
    competed), so every other resolve costs what it did.
    """
    if primary_id is None:
        return {}
    plays_a_source = any(
        loc.get("component_id") == primary_id
        and is_source_location(loc)
        and loc.get("storage_status") in _USABLE_STATUSES
        for loc in locations
    )
    if core is None:
        core = repo.find_meta_core(tenant_id, asset_id)
    if not plays_a_source and not (isinstance(core, dict) and core.get("source_asset_id")):
        # An ordinary file. (A derived asset — a range cut from a source — keeps playing
        # its SOURCE over its own range after it completes, even once pipelines have
        # given it representations of its own: the store is the original, and the
        # player that asked for a live-source asset plays this descriptor.)
        return {}
    descriptor = _descriptor(asset_id, core, winner)
    return {"playback": descriptor} if descriptor is not None else {}


def _single_component_hash(components: list[dict]) -> str | None:
    """The representation's content hash when it is ONE component that carries one.

    Connector intake stores the object's checksum on the component row (e.g. the
    CRC64NVME S3 computed), not on the representation row, so a connector-ingested
    ``source/original`` resolved with ``content_hash: null``. For a single-file
    representation the component's bytes ARE the representation, so its hash is the
    answer. A multi-component representation has no single content hash here.
    """
    if len(components) != 1:
        return None
    return components[0].get("content_hash") or None


def _frame_key(seq: dict, frame_number: int) -> str | None:
    """Compute the object URI for one frame — by template (dense) or index (sparse).

    Never enumerates, never lists S3. This is why a forty-thousand-frame sequence is
    one component carrying a descriptor rather than forty thousand components.
    """
    prefix = seq.get("prefix") or ""
    index = seq.get("index")
    if index:
        entry = next((e for e in index if int(e.get("frame", -1)) == frame_number), None)
        if entry is None:
            return None
        key = entry.get("key") or entry.get("uri") or ""
        if not key:
            return None
        if key.startswith("s3://") or (prefix and key.startswith(prefix)):
            return key
        return prefix + key
    template = seq.get("template")
    if not template:
        return None
    try:
        return prefix + (template % frame_number)
    except (TypeError, ValueError):
        return None


def resolve_frame(
    repo,
    *,
    tenant_id: str,
    asset_id: str,
    req: ResolveFrameRequest,
    ctx,
) -> dict:
    """Resolve a single frame of a ``frame_sequence`` / ``sprite_index`` representation."""
    candidates = [
        rep
        for rep in repo.list_representations(tenant_id, asset_id)
        if rep.get("structure") in {s.value for s in _SEQUENCE_STRUCTURES}
    ]
    match = rank_representations(candidates, accepts=req.accepts, constraints={})
    if match is None:
        return {"decision": "no_match", "reason": "absent", "purpose_requested": list(req.accepts)}

    winner = match.representation
    rep_id = winner["representation_id"]
    purpose = str(match.purpose)

    if not authorize_resolution(ctx, winner, action="asset:resolve"):
        return {"decision": "denied", "representation_id": rep_id}

    rows = repo.get_representation_subtree(tenant_id, asset_id, rep_id)
    components = [r for r in rows if r.get("entity_type") == "component"]
    seq_comp = next((c for c in components if c.get("sequence")), None)
    if seq_comp is None:
        return {"decision": "no_match", "reason": "absent", "representation_id": rep_id}
    seq = seq_comp["sequence"]

    rate = seq.get("rate") or 24
    frame_number = req.frame_number
    if frame_number is None:
        frame_number = int(round(float(req.timecode) * float(rate)))

    start = int(seq.get("start", 1))
    end = int(seq.get("end", start))
    if frame_number < start or frame_number > end:
        return {"decision": "out_of_range", "frame_number": frame_number}

    uri = _frame_key(seq, frame_number)
    if not uri:
        return {"decision": "out_of_range", "frame_number": frame_number}

    url, delivery = delivery_for(
        {"uri": uri, "origin": seq_comp.get("origin", "connector")},
        purpose=purpose,
        presigner=generate_presigned_url,
        media_domain=_media_domain(),
    )
    return {
        "decision": "resolved",
        "representation_id": rep_id,
        "purpose": purpose,
        "component": _strip(seq_comp),
        "frame_number": frame_number,
        "location": {"uri": uri, "signed_url": url, "delivery": delivery},
        "timecode": {"value": frame_number, "rate": rate},
    }
