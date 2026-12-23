"""GET /assets/<asset_id> — retrieve the four-axis asset tree."""

import os
import time

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from domain.base_metadata import BASE_NAMESPACE, base_view
from domain.lifecycle import lifecycle_view
from domain.media_timeline import live_source_fields
from domain.metadata_service import resolve_metadata_read
from domain.original_location import without_external
from domain.original_source import derive_original_source
from domain.source_facts import wire as source_facts_wire
from domain.source_location import in_trash
from domain.source_renditions import covered_range, covers_range, source_renditions_playable
from domain.summary_media import proxy_path_from_rows, thumbnail_path_from_rows
from domain.versions import summary_view, version_summary
from handler import app, logger, tracer
from infra.repositories import AssetRepository
from infra.tree import assemble_tree

from models import AssetTreeResponse, RepresentationResponse
from shared_utilities import get_current_context, json_response
from shared_utilities.time_utils import utc_iso

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))

# One-call detail payload. representations/relationships are
# accepted no-ops: the tree already embeds both, and the base shape never changes.
_ALLOWED_INCLUDES = frozenset(
    {"representations", "versions", "relationships", "metadata-summary", "externalLocations"}
)
#: ``include=externalLocations`` shows each copied asset's Original (``origin: external``)
#: in its component's locations. Without it the read is the one it was before the Original
#: existed: nodes and pipelines that read this response never see it.
_EXTERNAL_LOCATIONS = "externalLocations"

# User metadata keys/values must round-trip verbatim through the camelCase
# boundary (same preservation set as the dedicated metadata read).
_METADATA_PRESERVE_KEYS = frozenset({"metadata", "value"})
#: What a provider said is shown as it said it (``{provider, schema, data}``): its keys
#: and its store tags are never re-cased.
_FACTS_PRESERVE_KEYS = frozenset({"providerFacts", "provider_facts"})


def _source_facts_field(core: dict) -> dict:
    """``sourceFacts`` for an asset copied from another system; omitted otherwise."""
    facts = source_facts_wire(core)
    return {} if facts is None else {"sourceFacts": facts}


def _summary_wire(core: dict) -> dict | None:
    """``sourceRenditions``: the core's summary, the playing fields gated."""
    summary = core.get("source_renditions")
    if not isinstance(summary, dict):
        return None
    playable = source_renditions_playable(core, now_epoch=time.time())
    return {
        "revision": int(summary.get("revision") or 0),
        "provider": summary.get("provider") or None,
        "observedAt": summary.get("observed_at"),
        "playingExternalId": summary.get("playing_external_id") if playable else None,
        "playingRepresentationId": summary.get("playing_representation_id") if playable else None,
        "representationCount": int(summary.get("representation_count") or 0),
        "removedCount": int(summary.get("removed_count") or 0),
    }


def _origin_renditions(tenant_id: str, core: dict) -> dict | None:
    """``originSourceRenditions`` of a derived asset: its origin's active renditions by
    reference (one ``Query`` of the origin's ``REP#rep-rend-`` range and one core read),
    each with ``coversRange``, ``coveredRange`` and ``madeFrom``.
    Omitted when the origin is trashed or purged."""
    origin_id = core.get("source_asset_id")
    origin = _repository.find_meta_core(tenant_id, origin_id) if origin_id else None
    if in_trash(origin):
        return None
    derivation = core.get("derivation") if isinstance(core.get("derivation"), dict) else {}
    try:
        start, end = int(derivation["start"]), int(derivation["end"])
    except (KeyError, TypeError, ValueError):
        return None
    made_from = (derivation.get("origin_rendition") or {}).get("external_id")
    rows = _repository.list_rendition_rows(tenant_id, origin_id)
    tree = assemble_tree([{**origin, "entity_type": "asset_core"}, *rows])
    representations = []
    for rep in tree.get("representations", []):
        if rep.get("status") == "removed":
            continue
        wire = RepresentationResponse.model_validate(rep).model_dump(mode="json", by_alias=True)
        external_id = (rep.get("source_rendition") or {}).get("external_id")
        wire["coversRange"] = covers_range(rep, start, end)
        wire["coveredRange"] = covered_range(rep, start, end)
        wire["madeFrom"] = bool(made_from) and external_id == made_from
        representations.append(wire)
    summary = _summary_wire(origin) or {}
    return {
        "originAssetId": origin_id,
        "provider": summary.get("provider"),
        "observedAt": summary.get("observedAt"),
        "playingExternalId": summary.get("playingExternalId"),
        "representations": representations,
    }


def _derived_ranges(tenant_id: str, asset_id: str) -> list[dict]:
    """``derivedRanges`` of a source asset: per rule, the span its derived assets
    were registered over (``{ruleId, from, until}``, ns strings)."""
    out = []
    for rule_id in _repository.list_derived_rules(tenant_id, asset_id):
        span = _repository.derived_rule_span(tenant_id, asset_id, rule_id=rule_id)
        if span is not None:
            out.append({"ruleId": rule_id, "from": span["from"], "until": span["until"]})
    return out


def _rendition_fields(tenant_id: str, tree: dict) -> dict:
    """The renditions fields of an asset read; empty for an asset that watches nothing."""
    out: dict = {}
    summary = _summary_wire(tree)
    if summary is not None:
        out["sourceRenditions"] = summary
    if tree.get("source_asset_id"):
        origin = _origin_renditions(tenant_id, tree)
        if origin is not None:
            out["originSourceRenditions"] = origin
    elif tree.get("source_ref"):
        out["derivedRanges"] = _derived_ranges(tenant_id, tree["asset_id"])
    return out


def _parse_includes(params: dict) -> set[str]:
    raw = params.get("include")
    if not raw:
        return set()
    includes = {part.strip() for part in raw.split(",") if part.strip()}
    unknown = includes - _ALLOWED_INCLUDES
    if unknown:
        raise BadRequestError(
            f"Unknown include value(s): {', '.join(sorted(unknown))}. "
            f"Allowed: {', '.join(sorted(_ALLOWED_INCLUDES))}"
        )
    return includes


def _metadata_summary(tenant_id: str, asset_id: str) -> dict:
    """Active values + counts + status-chip fields only — no schemas, no error detail."""
    read = resolve_metadata_read(_repository, tenant_id=tenant_id, asset_id=asset_id)
    if read is None:  # unreachable after the tree read succeeded; kept deterministic
        raise NotFoundError(f"Asset {asset_id} not found")
    return {
        "metadata": read["metadata"],
        "namespaces": read["namespaces"],
        "compliance_status": read["compliance_status"],
        "validation_error_count": len(read.get("validation_errors") or []),
    }


def _version_summary(tenant_id: str, asset_id: str, rep: dict) -> dict | None:
    """``{current_label, version_count}`` for a representation's collapsed card.

    The stored summary when it was computed at the representation's current version
    set; otherwise (a representation written before summaries existed, or a writer that
    stopped between its version write and its refresh) it is recomputed from the
    version rows, stored for the next read (best-effort) and returned. A representation
    with no current version has none.
    """
    view = summary_view(rep)
    if view is not None or not rep.get("current_version_id"):
        return view
    rep_id = rep["representation_id"]
    computed = version_summary(
        _repository.list_representation_versions(tenant_id, asset_id, rep_id),
        rep["current_version_id"],
        int(rep.get("versions_rev") or 0),
    )
    try:
        _repository.set_version_summary(
            tenant_id,
            asset_id,
            rep_id,
            computed,
            expected_rev=computed["rev"],
            expected_current_version_id=rep["current_version_id"],
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "get_asset: version summary not stored",
            extra={"asset_id": asset_id, "representation_id": rep_id, "error": str(exc)},
        )
    return {"current_label": computed["current_label"], "version_count": computed["version_count"]}


@app.get("/assets/<asset_id>")
@tracer.capture_method
def get_asset(asset_id: str):
    """Return the assembled Asset -> Representation -> Component -> Location tree.

    ``?asAtEdition=N`` pins each representation's displayed version to the edition's
    pin-set (the edition manifest is attached under ``meta.edition``).

    Each representation carries ``versionSummary`` (``currentLabel``, ``versionCount``)
    for its current version set, repaired from the version rows when the stored one is
    missing or stale, and ``null`` under a pin to another version.

    ``?include=representations,versions,relationships,metadata-summary``
    embeds first-paint blocks additively: ``versions`` adds ``versionCount`` per
    representation, ``metadata-summary`` adds a top-level ``metadataSummary``.
    ``externalLocations`` adds the Original (``origin: external``) to the locations of
    the component it belongs to. Omitted includes are absent; the plain read's shape is
    unchanged.
    """
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    if params.get("fields") == "core":
        return _core_only(ctx.tenant_id, asset_id)
    includes = _parse_includes(params)

    # Only ``?include=externalLocations`` shows each copied asset's Original
    # (``origin: external``) after the copy in its component's locations. Nothing derived
    # from the rows below picks it: the thumbnail and proxy paths read the rows without it.
    tree_rows = _repository.get_asset_tree(
        ctx.tenant_id, asset_id, include_external=_EXTERNAL_LOCATIONS in includes
    )
    if not tree_rows:
        raise NotFoundError(f"Asset {asset_id} not found")
    rows = without_external(tree_rows)

    tree = assemble_tree(tree_rows)

    # ⭑ original marker: derived at read time from rep creation provenance.
    for rep in tree.get("representations", []):
        rep["original_source"] = derive_original_source(
            rep, asset_connector_id=tree.get("connector_id")
        )
        rep["version_summary"] = _version_summary(ctx.tenant_id, asset_id, rep)

    as_at_edition = params.get("asAtEdition") or params.get("as_at_edition")
    meta: dict | None = None
    if as_at_edition is not None:
        edition = _repository.get_edition(ctx.tenant_id, asset_id, int(as_at_edition))
        if edition is None:
            raise NotFoundError(f"Edition {as_at_edition} not found for asset {asset_id}")
        pinned = edition.get("representation_versions", {})
        for rep in tree.get("representations", []):
            if rep.get("representation_id") in pinned:
                if pinned[rep["representation_id"]] != rep.get("current_version_id"):
                    # The summary describes the current version, not the pinned one.
                    rep["version_summary"] = None
                rep["current_version_id"] = pinned[rep["representation_id"]]
        meta = {
            "edition": {"editionNumber": edition.get("edition_number"), "pinnedVersions": pinned}
        }

    payload = AssetTreeResponse.from_tree(tree).model_dump(mode="json", by_alias=True)
    # Lifecycle, holds and the command revision a client sends back on its next edit.
    # Hold reasons are for hold-authorized callers only, so they are not read here.
    payload.update(lifecycle_view(tree))
    # descriptive.base (description, tags) and the version a base edit sends back.
    payload["base"] = base_view(
        tree, _repository.get_meta_alias(ctx.tenant_id, asset_id, BASE_NAMESPACE)
    )

    # Unsigned /media/thumb path, same derivation and same key as the list read
    # (domain.summary_media). Kept even though Location responses now carry ``origin``: the
    # derivation also picks WHICH location is the thumbnail and builds the /media path, which
    # a client would otherwise have to reimplement. Derived from the rows we already hold, so
    # this costs no extra I/O, and omitted (not null) when the asset has no thumbnail yet,
    # matching GET /assets.
    thumbnail_path = thumbnail_path_from_rows(rows)
    if thumbnail_path:
        payload["thumbnailPath"] = thumbnail_path

    # Unsigned /media/proxy path for the managed viewing proxy, same derivation and
    # cookie authorization as thumbnailPath. Lets the asset-detail player stream the
    # video from the read response alone — no POST /resolve, no POST /media/sign-url.
    # Derived from the rows already held, so it costs no extra I/O, and omitted (not
    # null) when the asset has no managed viewing proxy yet.
    proxy_path = proxy_path_from_rows(rows)
    if proxy_path:
        payload["proxyPath"] = proxy_path

    # A live-source asset: its media timeline (liveness read now, never stored) and the
    # source its connector serves it from (``connectorId`` + ``sourceRef`` are what the
    # media Lambda passes to the connector's read route). Omitted for any other asset.
    payload.update(live_source_fields(tree, now_iso=utc_iso()))
    payload.update(_source_facts_field(tree))

    # A watched source's renditions.
    payload.update(_rendition_fields(ctx.tenant_id, tree))

    # Include blocks are attached post-dump so the plain read never grows
    # null-valued keys ("omitted includes are absent").
    if "versions" in includes:
        for rep in payload.get("representations", []):
            if rep.get("sourceRendition") is not None:
                # A rendition is rewritten in place and has no history.
                rep["versionCount"] = 0
                continue
            snapshots = _repository.list_representation_versions(
                ctx.tenant_id, asset_id, rep["representationId"]
            )
            rep["versionCount"] = len(snapshots)
    if "metadata-summary" in includes:
        payload["metadataSummary"] = _metadata_summary(ctx.tenant_id, asset_id)

    response = json_response(
        data=payload,
        meta=meta,
        preserve_keys=(_METADATA_PRESERVE_KEYS | _FACTS_PRESERVE_KEYS)
        if includes - {_EXTERNAL_LOCATIONS}
        else _FACTS_PRESERVE_KEYS,
    )
    # `rev` is the token the next command must name, so the read must never be cached.
    response.headers["Cache-Control"] = "no-store"
    return response


def _core_only(tenant_id: str, asset_id: str):
    """``?fields=core``: the asset's own fields from one ``GetItem`` of ``META#CORE``.

    For callers that need the asset's identity, status, connector and live-source
    fields (``mediaTimeline``, ``sourceRef``, ``sourceAssetId``, ``derivation``) and
    nothing of its tree: the media Lambda's viewer check and a pipeline node whose
    trigger did not carry them. The tree read costs the whole asset partition —
    every representation, relationship and (today) segment row — which grows with
    the asset's analysis; this costs one item (R5). ``representations`` is absent,
    not empty, so a caller cannot mistake the shape for a tree.
    """
    core = _repository.find_meta_core(tenant_id, asset_id)
    if in_trash(core):
        raise NotFoundError(f"Asset {asset_id} not found")
    tree = assemble_tree([{**core, "entity_type": "asset_core"}])
    payload = AssetTreeResponse.from_tree(tree).model_dump(mode="json", by_alias=True)
    payload.pop("representations", None)
    payload.pop("relationships", None)
    payload.update(lifecycle_view(core))
    payload.update(live_source_fields(core, now_iso=utc_iso()))
    payload.update(_source_facts_field(core))
    return json_response(data=payload)
