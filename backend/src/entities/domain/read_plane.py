"""Read-plane document builders — pure Python, no AWS imports.

Builds the one document the entity-page read plane consumes: the **relationship
document**, kind ``relationship`` in the tenant's ``entities`` content index, one per edge
whatever its source kind. An asset-sourced link and an entity-to-entity relationship differ
only in ``source_type`` (``asset`` or an entity type): most relationship types admit both,
so they are one document kind and one query.

Each endpoint's display is embedded (``source_display`` / ``target_display``, one shape:
``title, subtitle, thumbnail, type, tombstone, status``) so a section renders from one query
with no per-row hydration. An asset-sourced edge also carries the asset's ``predicates``
(the tenant's filterable asset fields) and ``source_search_text``, the analyzed text of its
title and string predicate values. The asset snapshot comes from the assets API.

Display binding resolution: an entity type's ENTITYTYPE# catalog row carries
``title_field`` / ``subtitle_field`` / ``thumbnail_field`` (persisted by
``project_schema_types``). The entity row's ``metadata`` mirror is
NAMESPACE-KEYED (``metadata[namespace] = {field: value}`` — the
production-alias mirror maintained by ``metadata_service``), so a bare field
binding is NOT flat-reachable there. A binding resolves in order: (1)
top-level item attribute, (2) flat ``metadata[binding]`` (legacy/loose
values), (3) dotted pointer ``namespace.field`` →
``metadata[namespace][field]``, (4) scan of the namespace sub-dicts in
``sorted(namespace)`` order (first hit wins — deterministic). A missing value
is ``None`` (omitted from display rendering). Default: ``title_field =
"name"``. Versioned-metadata ALIAS/VERSION rows are still never consulted —
the mirror carries production-aliased values only, and alias moves re-project
via the consumed ``MetadataAliasUpdated`` event.

Every projected document is stamped ``projected_at`` (the projection instant,
passed in by the caller — builders stay pure); the rebuild uses it to
identify and delete stale documents whose SoR row is gone.

Tenant isolation: every document carries ``tenant_id`` and its id is
``{tenant_id}:{relationship_id}``.
"""

from __future__ import annotations

from typing import Any

#: Platform-default asset predicate-field set — the fallback when no
#: capabilities-derived ASSETPRED# row exists and the cold-path read is
#: unavailable. Derived from the system_type_seeder's ``system.base`` asset
#: fields with ``filterable=True`` (title / externalId / tags / language /
#: contentDate — see backend/src/schema/workers/system_type_seeder/handler.py
#: ``_BASE_FIELDS``), the set composed into every asset schema.
DEFAULT_ASSET_PREDICATE_FIELDS: tuple[str, ...] = (
    "title",
    "externalId",
    "tags",
    "language",
    "contentDate",
)


def resolve_binding(item: dict[str, Any], binding: str | None) -> Any:
    """Resolve a presentation field binding against an entity item.

    The entity row's ``metadata`` mirror is namespace-keyed
    (``metadata[namespace] = {field: value}``), so resolution tries, in order
    (first non-``None`` hit wins):

    1. top-level item attribute,
    2. flat ``metadata[binding]`` (legacy/loose values),
    3. dotted pointer ``namespace.field`` → ``metadata[namespace][field]``,
    4. scan of the namespace sub-dicts in ``sorted(namespace)`` order —
       deterministic when two namespaces carry the same field name.

    Returns ``None`` when the binding is absent or unresolvable.
    """
    if not binding:
        return None
    if binding in item:
        return item.get(binding)
    metadata = item.get("metadata")
    if not isinstance(metadata, dict):
        return None
    flat = metadata.get(binding)
    if flat is not None:
        return flat
    if "." in binding:
        namespace, _, field = binding.partition(".")
        sub = metadata.get(namespace)
        if isinstance(sub, dict):
            value = sub.get(field)
            if value is not None:
                return value
    for namespace in sorted(metadata):
        sub = metadata[namespace]
        if isinstance(sub, dict):
            value = sub.get(binding)
            if value is not None:
                return value
    return None


def build_entity_display(
    item: dict[str, Any] | None,
    type_row: dict[str, Any] | None,
    *,
    entity_type_id: str = "",
) -> dict[str, Any]:
    """Build a ``*_display`` sub-doc for one relationship endpoint.

    ``item`` is the authoritative ENTITY# row (``None`` for a dangling
    endpoint — it projects ``tombstone: true`` with whatever snapshot is
    known, here the type only). ``type_row`` is the ENTITYTYPE# catalog row
    carrying the presentation bindings (``None`` → defaults: title = name).
    A soft-deleted item (``status == "deleted"``) keeps its display snapshot
    and is flagged ``tombstone: true``.
    """
    if item is None:
        return {
            "title": "",
            "subtitle": None,
            "thumbnail": None,
            "type": entity_type_id,
            "tombstone": True,
        }
    bindings = type_row or {}
    title = resolve_binding(item, bindings.get("title_field") or "name")
    if title is None:
        title = item.get("name", "")
    display: dict[str, Any] = {
        "title": str(title),
        "subtitle": resolve_binding(item, bindings.get("subtitle_field")),
        "thumbnail": resolve_binding(item, bindings.get("thumbnail_field")),
        "type": item.get("entity_type_id", entity_type_id),
        "tombstone": item.get("status") == "deleted",
    }
    geo = geo_point_of(resolve_binding(item, bindings.get("geo_field")))
    if geo is not None:
        # Present only when the type declares a geo role AND the instance holds a
        # valid point, so "no key" means one thing — nothing to plot — and a
        # malformed stored value cannot reach a map as a pin at (0, 0).
        display["geo"] = geo
    return display


#: WGS-84 bounds, the same pair the schema compiler puts on a ``geoPoint``.
_LAT_BOUND = 90.0
_LON_BOUND = 180.0


def _coordinate(value: Any, bound: float) -> float | None:
    """A finite number within ``[-bound, bound]``, else ``None``.

    Booleans are refused explicitly (``True`` is an ``int`` in Python), and a
    ``Decimal`` — which is what DynamoDB hands back for every number — is accepted.
    """
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number if -bound <= number <= bound else None


def geo_point_of(value: Any) -> dict[str, float] | None:
    """A ``{lat, lon}`` WGS-84 point out of a stored ``geoPoint`` value, or ``None``.

    ``lat``/``lon`` only — the compiled contract's member names (``compiler.py``).
    The removed ``latitude``/``longitude`` spellings are NOT read: a value stored
    under them is a data defect, and plotting it would hide the defect.
    """
    if not isinstance(value, dict):
        return None
    lat = _coordinate(value.get("lat"), _LAT_BOUND)
    lon = _coordinate(value.get("lon"), _LON_BOUND)
    if lat is None or lon is None:
        return None
    return {"lat": lat, "lon": lon}


def source_search_text(display: dict[str, Any], predicates: dict[str, Any]) -> str:
    """The analyzed text of an asset-sourced edge: its title, then each string predicate.

    Lists of strings are joined; numbers, booleans and dates-as-structures are left out,
    because word search over them would match nothing a person typed.
    """
    parts: list[str] = []
    title = display.get("title")
    if isinstance(title, str) and title:
        parts.append(title)
    for value in predicates.values():
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(value, list):
            parts.extend(v for v in value if isinstance(v, str))
    return " ".join(dict.fromkeys(p for p in parts if p))


#: Stamp origin -> the actor type a reader is told. The Activity plane's vocabulary
#: (``domain.activity.ACTOR_TYPES``), so a link and its Activity row name the same actor
#: the same way.
_LINKED_BY_TYPES = frozenset(
    {"user", "api_key", "service", "system", "pipeline", "agent", "connector"}
)


def linked_by(stamp: dict[str, Any] | None, created_by: Any = "") -> dict[str, str]:
    """``{type, id, name, execution_id}`` for the actor that made a link.

    Read from the link's provenance stamp, the one verified statement of who caused the
    write. ``name`` is the pipeline's or agent's name AS IT WAS when the link was written
    (``nameAtWrite``), so a later rename does not rewrite history; it is empty for a
    person, whose name the reader resolves from the directory, and for the system.
    ``execution_id`` is the pipeline run to open, when there was one.

    A link with no stamp (written before stamping) yields ``type: ""``: the reader then
    knows only the id and must not guess what kind of thing it names.
    """
    stamp = stamp if isinstance(stamp, dict) else {}
    actor = stamp.get("actor") if isinstance(stamp.get("actor"), dict) else {}
    actor_id = str(actor.get("id") or created_by or "")
    if not stamp:
        return {"type": "", "id": actor_id, "name": "", "execution_id": ""}

    origin = str(stamp.get("origin") or "system")
    kind = str(actor.get("kind") or "")
    actor_type = {
        "user": "api_key" if kind == "api_key" else "user",
        "system": "service" if kind == "service" else "system",
    }.get(origin, origin)
    if actor_type not in _LINKED_BY_TYPES:
        actor_type = "system"

    run = stamp.get("writerRun") if isinstance(stamp.get("writerRun"), dict) else {}
    agent_run = stamp.get("agentRun") if isinstance(stamp.get("agentRun"), dict) else {}
    name = ""
    if run:
        pipeline = run.get("pipeline") if isinstance(run.get("pipeline"), dict) else {}
        name = str(pipeline.get("nameAtWrite") or "")
    elif agent_run:
        agent = agent_run.get("agent") if isinstance(agent_run.get("agent"), dict) else {}
        name = str(agent.get("nameAtWrite") or "")
    return {
        "type": actor_type,
        "id": actor_id,
        "name": name.strip(),
        "execution_id": str(run.get("executionId") or ""),
    }


def build_relationship_doc(
    forward: dict[str, Any],
    source_display: dict[str, Any],
    target_display: dict[str, Any],
    *,
    projected_at: str,
    predicates: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the relationship document from the forward (system-of-record) row.

    ``predicates`` is passed for an asset-sourced edge only; it adds the asset's predicate
    values and ``source_search_text``. ``projected_at`` is the instant of THIS projection
    (caller-supplied to keep the builder pure); the rebuild's stale sweep keys on it.
    """
    doc: dict[str, Any] = {
        "document_kind": "relationship",
        "tenant_id": forward.get("tenant_id", ""),
        "relationship_id": forward.get("relationship_id", ""),
        "relationship_type": forward.get("relationship_type", ""),
        "source_id": forward.get("source_id", ""),
        "source_type": forward.get("source_type", ""),
        "target_id": forward.get("target_id", ""),
        "target_type": forward.get("target_type", ""),
        # Its own unindexed field, never the shared ``metadata`` root: block mappings add
        # typed ``metadata.{namespace}`` paths there, and an edge key that met one would
        # fail the write.
        "edge_metadata": forward.get("metadata") or {},
        "created_at": forward.get("created_at", ""),
        "created_by": forward.get("created_by", ""),
        # WHO made the link, named. ``created_by`` is a bare actor id: a pipeline's id
        # or a user's, with nothing to say which, so a reader could only print it raw.
        # Not in the index mapping: the relationship mapping is ``dynamic: false``, so
        # this rides ``_source`` unindexed, which is all a display block needs.
        "linked_by": linked_by(forward.get("provenance"), forward.get("created_by")),
        "source_display": source_display,
        "target_display": target_display,
        "projected_at": projected_at,
    }
    if predicates is not None:
        doc["predicates"] = predicates
        doc["source_search_text"] = source_search_text(source_display, predicates)
    return doc


def extract_filterable_asset_fields(capabilities_document: dict[str, Any]) -> list[str]:
    """Extract the asset family's ``filterable=true`` keys from a capabilities doc.

    ``capabilities_document`` is the ``data`` body of
    ``GET /v1/schemas/capabilities`` — ``resolvableTypes.asset.keys`` maps each
    key to its capability tuple. Returns a sorted list (deterministic row
    content); empty when the document carries no asset family.
    """
    resolvable = capabilities_document.get("resolvableTypes") or {}
    asset_entry = resolvable.get("asset") or {}
    keys = asset_entry.get("keys") or {}
    fields = [
        name
        for name, entry in keys.items()
        if isinstance(entry, dict) and entry.get("filterable") is True
    ]
    return sorted(fields)
