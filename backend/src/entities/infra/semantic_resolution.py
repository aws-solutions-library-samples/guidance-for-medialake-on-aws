"""Resolving every fact the semantic validator judges against — the impure half.

The validator itself is pure (``domain/view_semantics.py``): it cannot read a table or
call a service. This module resolves the facts and hands them over, and it lives in
``infra/`` rather than beside a route because **two callers need identical answers**:

* ``views_api/routes/semantic_gate.py`` — the save and publish gates;
* ``workers/revalidate_views`` — the drift plane.

Those two must agree. A view that publishes clean and is then flagged by the drift plane,
or the reverse, is a system arguing with itself in front of an admin who cannot see either
half. So there is one resolver, in the domain layer both Lambdas already mount, and the
worker is not permitted its own copy. This module's predecessor was written inside the
views API and said so in its docstring — "will run identically in the revalidation
worker" — which is a promise a second copy could not keep.

## Four resolution sources, four different failure postures

* **Relationship types** — the ``RELTYPE#`` projection, merged system-wins through
  ``merge_relationship_types`` so "does this exist" gets the SAME answer the type catalog
  gives ``GET /entities/relationship-types``. A read failure yields ``None``, which SKIPS
  the relationship rules rather than failing them.
* **Field sets** — the type's bound schema, resolved through the compiled-artifact path
  (``GET /v1/schemas/blocks/{id}/versions/{major}/artifact``). Unresolvable ⇒ the type is ABSENT from
  the map, and every field-level rule skips. Never an empty ``FieldSet``: empty means
  "this type has no fields", which would fail every binding on the page.
* **Asset predicate fields** — the tenant's ``ASSETPRED#`` row. Row-absent = unknown ⇒
  skip; row-present = authoritative verbatim, even when empty.
* **Workflow ids** — the local workflow-existence projection, and ``None`` until a full
  reconciliation has stamped its completeness marker. The projection exists; the
  marker is what stops an event-fed set that starts EMPTY from reporting that every
  workflow in the tenant is missing.

## Why unresolvable is silence rather than refusal

The AC requires that capped or unresolvable types are "never false-flagged". The Schema
Service exposes no truncation marker (a coordinated ask, filed), so the distinction cannot
be read off the capabilities document. It can be enforced from the other side, which is
what this module does: **supply a fact only when it is complete and authoritative.** An
incomplete answer is passed as ``None``, the rules that need it skip, and
``fieldSetResolved`` rides on the response so a client can tell "clean" from "unchecked".

"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from aws_lambda_powertools import Logger
from domain.field_summary import field_summaries_from_row
from domain.relationship_types import (
    STATUS_DEPRECATED,
    merge_relationship_types,
    relationship_type_from_row,
)
from domain.schema_validator import capabilities_by_name as _capabilities_by_name
from domain.view_definitions import SCOPE_PLATFORM, SCOPE_TENANT
from domain.view_semantics import (
    FieldSet,
    RelationshipContract,
    ResolutionInputs,
    table_row_types,
)
from domain.workflow_projection import known_workflow_ids
from infra.entity_type_authority import confirm_relationship_type
from infra.repositories import SYSTEM_TENANT_ID, EntityRepository

logger = Logger()

_entity_repository = EntityRepository()

#: One validator per CONTAINER, not one per call.
#:
#: ``build_default_validator()`` constructs a fresh ``CompiledSchemaValidator`` with
#: an empty ``_memo``, so calling it per request made the artifact memo unreachable by
#: construction: every save paid ``1 + N`` synchronous Schema calls (one for the
#: entity type, one per bound relationship type) — exactly the cost
#: ``resolve_entity_artifact``'s docstring says a shared accessor exists to avoid.
_validator: Any = None


def _schema_validator() -> Any:
    """The container-scoped compiled-artifact resolver, or ``None`` if unbuildable."""
    global _validator
    if _validator is None:
        from infra.schema_validator_adapter import build_default_validator

        _validator = build_default_validator()
    return _validator


#: The capability key carrying a field's DECLARED type — the channel the schema
#: domain mandates for exactly this validator.
#:
#: ``field_types.GEO_FIELD_TYPES``' own docstring names "the map-binding
#: validator" as a consumer and states the contract: read the capabilities
#: document's type VALUE, never import the schema domain (different Lambda layer).
#: **Two artifact shapes carry this, and the KEY differs between them**.
#: V1's ``compiler.py`` writes ``x-medialake-capabilities[name]["fieldType"]``; V2's
#: ``block_compiler.py`` keys the same map by ``(blockId, fieldId)`` — ``"blk-…:fld-…"`` —
#: because a block mounted twice must yield ONE entry, which is also why a mount may not
#: tighten a capability flag: there is one slot for the answer.
#:
#: So a name lookup finds nothing in a V2 artifact, and the ``properties`` fallback below does
#: not save it: V2 properties are ``$ref``s into ``$defs``, so ``spec["type"]`` is absent too.
#: The result would be an EMPTY declared-type map on a V2 artifact — every map and timeline
#: binding unvalidated, silently, because an absent type reads the same as an unbound field.
#:
#: :func:`domain.schema_validator.capabilities_by_name` therefore indexes by the entry's own
#: ``name`` attribute, which **both** shapes carry. That is shape-tolerant without needing a version flag, which matters
#: because the V2 schema design keeps nothing backwards compatible and there is no shape version to branch on.
#:
#: The compiled PROPERTY is the wrong place to look: the compiler lowers ``date``
#: to ``{"type": "string", "format": "date"}`` and ``geoPoint`` to
#: ``{"type": "object", …}``, so a validator reading ``properties[name]["type"]``
#: sees ``string``/``object`` and concludes every map and every timeline is
#: mis-bound. That is the failure mode this constant exists to avoid.
_TYPE_CAPABILITY_KEY = "fieldType"

#: Property-level fallback, used ONLY when the capabilities block carries no
#: ``fieldType`` for a field (a pre-``fieldType`` artifact). A JSON carrier type
#: never satisfies a geo/timeline rule, which is correct: an artifact that cannot
#: state the declared type must not be used to accuse a binding.
_PROPERTY_TYPE_KEY = "type"


# ---------------------------------------------------------------------------
# Relationship catalog
# ---------------------------------------------------------------------------


def _referenced_relationship_ids(definition: Any) -> set[str]:
    """Relationship type ids this definition actually binds.

    Only these get an edge-metadata resolve. Resolving the whole catalog would
    turn one draft save into N schema calls for types the page never mentions.
    """
    out: set[str] = set()
    sections = (definition or {}).get("sections")
    for section in sections if isinstance(sections, list) else []:
        profile = section.get("relationshipProfile") if isinstance(section, dict) else None
        if not isinstance(profile, dict):
            continue
        rel_id = profile.get("relationshipType")
        if isinstance(rel_id, str) and rel_id:
            out.add(rel_id)
        # A `via` profile's rows are the SECOND hop's edges, so its edge fields and its
        # existence are judged on that type too.
        via = profile.get("via")
        via_id = via.get("relationshipType") if isinstance(via, dict) else None
        if isinstance(via_id, str) and via_id:
            out.add(via_id)
    return out


def _with_edge_fields(
    tenant_id: str,
    contracts: dict[str, RelationshipContract],
    referenced: set[str],
    schema_ids: dict[str, str],
    majors: dict[str, int] | None = None,
) -> dict[str, RelationshipContract]:
    """Fill ``edge_fields`` on the referenced contracts, leaving the rest unknown.

    Resolved from the relationship schema's COMPILED ARTIFACT through the same
    artifact read the entity field sets use, because the
    ``RELTYPE#`` projection does not store the field list: the Schema Service
    enriches ``SchemaVersionPublished`` with the endpoint contract and the
    presentation block, but not the version's ``fields``. That makes this the
    AC's "sanctioned authoritative Schema fallback on projection miss", used for
    the one fact the projection is missing.

    A failed resolve leaves ``edge_fields=None`` (unknown ⇒ the rule skips), which
    is why each id is resolved independently rather than in one try block: one
    unresolvable relationship type must not silence the rule for the others.

    **Only contracts whose row carries no field summary are resolved**: the
    publish events now carry the summary and ``_relationship_contracts`` reads it off the
    row, so this is the projection-miss path for rows written before that. It is never
    attempted on behalf of the SYSTEM partition — the authorizer refuses a reserved tenant
    id, so the call is doomed and its 401 reads like a Schema outage (the platform-scope
    hydration logged one per referenced contract).

    The artifact is read at the relationship type's newest live major (``majors``, off the row's
    ``resolvable_major``), the same major its entity-type counterpart is read at; major 1 only
    when nothing says otherwise.
    """
    if not referenced:
        return contracts
    unresolved = sorted(
        rel_id
        for rel_id in referenced
        if rel_id in contracts and contracts[rel_id].edge_fields is None
    )
    if not unresolved or tenant_id == SYSTEM_TENANT_ID:
        return contracts
    try:
        validator = _schema_validator()
    except Exception:
        logger.warning("edge-metadata resolver unavailable; edge-field rule skipped", exc_info=True)
        return contracts

    for rel_id in unresolved:
        contract = contracts.get(rel_id)
        schema_id = schema_ids.get(rel_id)
        if contract is None or not schema_id:
            continue
        try:
            artifact = validator.resolve_relationship_artifact(
                tenant_id, schema_id, (majors or {}).get(rel_id) or 1
            )
            field_set = (
                _field_set_from_compiled(artifact.compiled_schema or {})
                if artifact is not None
                else None
            )
        except Exception:
            logger.warning(
                "edge-metadata resolution failed; edge-field rule skipped for this type",
                extra={"relationship_type_id": rel_id},
                exc_info=True,
            )
            continue
        if field_set is not None:
            contracts[rel_id] = replace(contract, edge_fields=field_set.names)
    return contracts


def _confirm_missing_relationship_types(
    tenant_id: str,
    contracts: dict[str, RelationshipContract],
    schema_ids: dict[str, str],
    referenced: set[str],
    majors: dict[str, int] | None = None,
) -> None:
    """Fill in, in place, any referenced relationship type the projection has not caught
    up to yet — see :func:`infra.entity_type_authority.confirm_relationship_type`.

    Mutates ``contracts``/``schema_ids`` rather than returning a new mapping so the
    caller's single dict stays the one source `_with_edge_fields` and the validator both
    read; a parallel "fallback contracts" dict would be a second place these could
    disagree. Only ever ADDS a row — a type the projection already answered for is never
    second-guessed, which keeps this fallback inert on the warm path it is not meant for.

    A ``DRAFT`` verdict adds a contract row with EMPTY endpoint sets rather than leaving
    the type missing: `_relationship_findings` reads an empty ``source_types``/
    ``target_types`` pair as "no endpoint constraint", which is the correct reading for
    a type that is not yet a published contract — there is nothing to judge legality
    against either way, and the alternative (leaving it missing) is what reads as
    "unknown" and raises `CODE_RELATIONSHIP_UNKNOWN`.
    """
    from infra.entity_type_authority import RelationshipTypeVerdict

    for rel_id in sorted(referenced - contracts.keys()):
        try:
            confirmation = confirm_relationship_type(rel_id, tenant_id)
        except Exception:  # noqa: BLE001 — a projection miss must stay a miss, not a 500
            logger.warning(
                "Relationship-type confirmation raised; treated as still unresolved",
                extra={"relationship_type_id": rel_id},
                exc_info=True,
            )
            continue

        if confirmation.verdict is RelationshipTypeVerdict.DRAFT:
            contracts[rel_id] = RelationshipContract(id=rel_id)
            continue
        if confirmation.verdict is not RelationshipTypeVerdict.EXISTS:
            continue

        confirmed = confirmation.contract or {}
        contracts[rel_id] = RelationshipContract(
            id=rel_id,
            source_types=frozenset(confirmed["source_types"]),
            target_types=frozenset(confirmed["target_types"]),
            deprecated=confirmed["deprecated"],
            hierarchy=confirmed["hierarchy"],
        )
        schema_id = confirmed.get("source_schema_id")
        if isinstance(schema_id, str) and schema_id:
            schema_ids[rel_id] = schema_id
        if majors is not None and confirmed.get("resolvable_major"):
            majors[rel_id] = int(confirmed["resolvable_major"])


def _relationship_contracts(
    tenant_id: str,
) -> tuple[dict[str, RelationshipContract], dict[str, str], dict[str, int]] | None:
    """Merged relationship contracts, each one's source schema id and newest live major, or ``None``.

    The schema ids ride along because :func:`_with_edge_fields` needs them to
    resolve edge metadata, and re-reading the projection to get them would double
    the DynamoDB reads on every draft save.

    Merged through the domain's own ``merge_relationship_types`` (system-wins,
    deprecated-tenant-dropped) so the validator's "exists" answer cannot disagree
    with what the catalog endpoint reports — a raw row scan would let a deprecated
    tenant row shadow a live system type. Note the merge takes ONE flat list and
    reads ``origin`` off each row; it does not take two partitions.

    The merge **drops** deprecated types entirely, which is right for a catalog
    the UI lists and wrong for a validator: a definition pointing at a deprecated
    type would read as "never existed". So the dropped deprecated ids are added
    back explicitly, marked, because the author's fix differs — an unknown type is
    a typo, a deprecated one needs migrating to its replacement.
    """
    try:
        rows: list[dict[str, Any]] = list(
            _entity_repository.list_relationship_types(SYSTEM_TENANT_ID)
        )
        if tenant_id != SYSTEM_TENANT_ID:
            rows += list(_entity_repository.list_relationship_types(tenant_id))
        projected = [relationship_type_from_row(r) for r in rows]
        merged = merge_relationship_types(projected)
    except Exception:
        logger.warning("relationship-type read failed; relationship rules skipped", exc_info=True)
        return None

    contracts: dict[str, RelationshipContract] = {}
    schema_ids: dict[str, str] = {}
    majors: dict[str, int] = {}
    for item in merged:
        contracts[item.id] = RelationshipContract(
            id=item.id,
            source_types=frozenset(item.source_types or ()),
            target_types=frozenset(item.target_types or ()),
            deprecated=False,
            # Carried through for the wizard: its archetype ladder opens on
            # "does this type sit in a parent/child contract?", and this flag is the
            # only registry fact that answers it. It was dropped here until then,
            # which meant the pure layer could not see a fact the store held.
            hierarchy=bool(getattr(item, "hierarchy", False)),
            # Straight off the row when the publish carried a field summary;
            # `_with_edge_fields` resolves only the contracts whose row has none.
            edge_fields=_edge_field_names(item),
        )
        if isinstance(item.source_schema_id, str) and item.source_schema_id:
            schema_ids[item.id] = item.source_schema_id
        if item.resolvable_major:
            majors[item.id] = item.resolvable_major
    for item in projected:
        # A tenant row deprecated while a LIVE system type shares its slug is not
        # deprecated from the author's point of view — system won, so skip it.
        if (item.status or "") == STATUS_DEPRECATED and item.id not in contracts:
            contracts[item.id] = RelationshipContract(
                id=item.id,
                source_types=frozenset(item.source_types or ()),
                target_types=frozenset(item.target_types or ()),
                deprecated=True,
                hierarchy=bool(getattr(item, "hierarchy", False)),
                edge_fields=_edge_field_names(item),
            )
    return contracts, schema_ids, majors


def _edge_field_names(item: Any) -> frozenset[str] | None:
    """A projected contract's edge field names, or ``None`` when its row carries none."""
    summaries = getattr(item, "edge_fields", None)
    if summaries is None:
        return None
    return frozenset(summary.name for summary in summaries)


# ---------------------------------------------------------------------------
# Field sets
# ---------------------------------------------------------------------------


def _field_set_from_compiled(compiled: dict[str, Any]) -> FieldSet | None:
    """Read names / declared types / queryability off a compiled artifact.

    Returns ``None`` when the artifact carries no ``properties`` — an artifact
    without a property map tells us nothing about the type's fields, and treating
    that as "no fields" would fail every binding.
    """
    properties = compiled.get("properties")
    if not isinstance(properties, dict) or not properties:
        return None
    capabilities = _capabilities_by_name(compiled.get("x-medialake-capabilities"))

    names: set[str] = set()
    types: dict[str, str] = {}
    for name, spec in properties.items():
        if not isinstance(name, str):
            continue
        names.add(name)
        cap = capabilities.get(name, {})
        declared = cap.get(_TYPE_CAPABILITY_KEY)
        if isinstance(declared, str) and declared:
            types[name] = declared
        elif isinstance(spec, dict) and isinstance(spec.get(_PROPERTY_TYPE_KEY), str):
            types[name] = spec[_PROPERTY_TYPE_KEY]
    return FieldSet(names=frozenset(names), types=types)


def _field_sets(tenant_id: str, entity_type_id: str) -> dict[str, FieldSet] | None:
    """Resolve the ONE type this definition binds. Absent key ⇒ rules skip.

    Only the definition's own type is resolved: a view binds exactly one type, and
    resolving the whole catalog would turn one save into N schema resolves.

    ## The SYSTEM partition cannot resolve a field set, and asking is worse than not

    The Schema Service's resolve route is tenant-scoped and the platform authorizer
    **rejects ``SYSTEM`` as a tenant id** — correctly: it is a reserved provenance
    partition that owns the shipped library, not a tenant. So a resolve on behalf of the
    SYSTEM partition is denied at the gateway, every time, by design.

    Found by deploying: both platform seeds came back ``field_set_resolved: false`` with
    "Schema resolve returned non-2xx" in the log, and the authorizer's own audit trail
    saying ``Tenant id 'SYSTEM' is reserved``. The call is skipped rather than attempted
    because a doomed request per view per sweep is not free, and — much worse — its failure
    is indistinguishable from a real Schema Service outage. Skipping makes the resulting
    ``unchecked`` flag mean one precise thing instead of two.

    This is not a gap the drift plane could close by picking a tenant to resolve against.
    A platform seed is rendered by N tenants through the platform fallback, and its bindings
    have to hold against *each* of their field sets — the same per-tenant enforcement gap
    ``relationship_catalog_authoritative`` documents. Naming one arbitrary tenant would
    trade a known blind spot for a confident wrong answer. A system-scoped resolve route is
    filed.

    **The row's field summary answers first, in every partition**. The publish events carry the type's field names and declared types and the
    projection stores them on the ``ENTITYTYPE#`` row, so a seeded type (whose block a
    tenant-scoped resolve cannot see) and a platform view (resolved on behalf of SYSTEM)
    both get a field set without a Schema call. The artifact resolve below is the
    projection-miss path for a row written before the summary existed — tenant partitions
    only, for the reason above.
    """
    if not entity_type_id:
        return {}
    try:
        row = _entity_type_row(tenant_id, entity_type_id)
    except Exception:
        logger.warning(
            "entity-type row read failed; field rules skipped",
            extra={"entity_type_id": entity_type_id},
            exc_info=True,
        )
        return {}
    summaries = field_summaries_from_row((row or {}).get("fields"))
    if summaries is not None:
        return {
            entity_type_id: FieldSet(
                names=frozenset(summary.name for summary in summaries),
                types={summary.name: summary.type for summary in summaries},
            )
        }
    if tenant_id == SYSTEM_TENANT_ID:
        logger.debug(
            "SYSTEM partition resolve skipped; the route is tenant-scoped and SYSTEM is "
            "not a tenant. The view is reported unchecked.",
            extra={"entity_type_id": entity_type_id},
        )
        return {}
    try:
        schema_id = (row or {}).get("source_schema_id")
        if not isinstance(schema_id, str) or not schema_id:
            # An ungoverned type has no schema to resolve — not an error, just
            # nothing to check bindings against.
            return {}
        # The major new writes are checked against, projected onto the type row.
        major = int((row or {}).get("resolvable_major") or 1)
        artifact = _schema_validator().resolve_entity_artifact(tenant_id, schema_id, major)
        if artifact is None:
            return {}
        field_set = _field_set_from_compiled(artifact.compiled_schema or {})
        return {entity_type_id: field_set} if field_set else {}
    except Exception:
        logger.warning(
            "field-set resolution failed; field rules skipped",
            extra={"entity_type_id": entity_type_id},
            exc_info=True,
        )
        return {}


def _row_field_sets(tenant_id: str, type_ids: frozenset[str]) -> dict[str, FieldSet]:
    """Field sets for the types a table's ``target`` and ``length`` columns read.

    From the ``ENTITYTYPE#`` rows' field summaries only, tenant partition first and then
    SYSTEM: two catalog reads however many types are asked for, and no Schema call. A type
    with no row or no summary is left OUT: ``ENTITYVIEW-049`` then judges the names against
    the types that remain, and a name none of them declares is only a warning
    (``ENTITYVIEW-050``) that names the types left out. Types are never filled in from the
    shipped catalogue; only what this tenant has installed counts.
    """
    if not type_ids:
        return {}
    found: dict[str, FieldSet] = {}
    for partition in (tenant_id, SYSTEM_TENANT_ID):
        try:
            rows = _entity_repository.list_entity_types(partition)
        except Exception:
            logger.warning(
                "entity-type catalog read failed; target-column rule may skip",
                extra={"partition_is_system": partition == SYSTEM_TENANT_ID},
                exc_info=True,
            )
            continue
        for row in rows:
            type_id = row.get("entity_type_id")
            if type_id not in type_ids or type_id in found:
                continue
            summaries = field_summaries_from_row(row.get("fields"))
            if summaries is not None:
                found[type_id] = FieldSet(
                    names=frozenset(summary.name for summary in summaries),
                    types={summary.name: summary.type for summary in summaries},
                )
    return found


def _asset_predicate_fields(tenant_id: str) -> frozenset[str] | None:
    """The tenant's filterable ASSET field set (``ASSETPRED#v1``), or ``None``.

    The asset predicate-field projection: the ``filterable=true`` keys of the asset family, kept
    fresh by the read-plane worker's cold-path capabilities read. This is what a
    ``savedFilters`` predicate must name — the entity type's own queryable fields
    are the wrong universe entirely.

    Row-absent and fields-empty are DISTINCT, mirroring ``_predicate_fields`` in the
    read-plane worker: an existing row is authoritative verbatim (even empty —
    capabilities said nothing is filterable), while no row at all means unknown and
    the rule skips. The platform default set is deliberately NOT substituted here:
    guessing a set in order to refuse an author is what never-false-flag forbids.
    """
    try:
        row = _entity_repository.get_asset_predicate_fields(tenant_id)
    except Exception:
        logger.warning("asset predicate-field read failed; saved-filter rule skipped")
        return None
    if row is None:
        return None
    return frozenset(str(f) for f in row.get("fields") or [])


def _entity_type_row(tenant_id: str, entity_type_id: str) -> dict[str, Any] | None:
    """The ENTITYTYPE# projection row for a slug (tenant first, then SYSTEM)."""
    for partition in (tenant_id, SYSTEM_TENANT_ID):
        try:
            rows = _entity_repository.list_entity_types(partition)
        except Exception:
            continue
        for row in rows:
            if row.get("entity_type_id") == entity_type_id:
                return row
    return None


# ---------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------


def build_resolution_inputs(
    definition: Any, tenant_id: str, entity_type_id: str, *, scope: str = SCOPE_TENANT
) -> ResolutionInputs:
    """Gather every fact the validator resolves against.

    ``definition`` is read ONLY to discover which relationship types are actually
    bound, so edge metadata is resolved for those and no others.

    ``scope`` decides whether the relationship catalog we can read is the one this
    definition will be RESOLVED against. For a tenant view it is — the tenant's own
    catalog is what its pages read. For a ``platform`` view it is not: relationship
    types are imported per tenant (only ``part-of`` is system-seeded), so a platform
    definition is written against the SYSTEM partition and later resolved against N
    tenant catalogs its author cannot see.

    Both halves of that were verified against the shipped content rather than
    assumed. The two auto-hydrated seeds bind ``affiliatedWith`` /
    ``hasParticipant`` / ``shotAt``; ``shotAt`` is defined nowhere in the repo, and
    the shipped ``affiliatedWith`` (``person → organization``) excludes
    ``location``, whose page binds it — while a live account holds a broader
    tenant-imported version (``person``/``location`` → ``organization``) under
    which the same section is legal. So drawing ANY conclusion here — existence,
    deprecation, or endpoint legality — would refuse the platform's own reference
    compositions and fail deploy-time hydration plus the 6-hourly reconciliation
    sweep. Per-tenant enforcement is the drift plane's job.
    """
    resolved = _relationship_contracts(tenant_id)
    relationship_types: dict[str, RelationshipContract] | None = None
    if resolved is not None:
        contracts, schema_ids, majors = resolved
        referenced = _referenced_relationship_ids(definition)
        if scope != SCOPE_PLATFORM:
            # The same race `entity_type_authority.confirm_entity_type` exists for, one
            # level deeper: a referenced relationship type the projection has not caught
            # up to yet reads as unknown and refuses the save (ENTITYVIEW-010), even
            # though the Templates import job that is calling us just published it a
            # few hundred milliseconds ago in the SAME run. Scoped to referenced-but-
            # missing ids only — same discipline `_with_edge_fields` already follows —
            # so a definition binding nothing new costs no extra Schema calls. Gated on
            # the same tenant-scope condition as `relationship_catalog_authoritative`:
            # confirming against one tenant's catalog on behalf of a platform-scope
            # definition would be exactly the per-tenant-enforcement mistake that flag
            # exists to prevent.
            _confirm_missing_relationship_types(
                tenant_id, contracts, schema_ids, referenced, majors
            )
        relationship_types = _with_edge_fields(tenant_id, contracts, referenced, schema_ids, majors)
    field_sets = _field_sets(tenant_id, entity_type_id)
    # A relationship table may draw columns from the LINKED entities' own fields
    # (`tableColumns`, sources `target` and `length`). Those names are judged against the
    # types the rows can be (ENTITYVIEW-049), so their field sets are read too: only when
    # such a column is authored, and never overriding the page type's own set.
    row_types = table_row_types(definition, relationship_types, entity_type_id)
    if field_sets is not None and row_types:
        extra = _row_field_sets(tenant_id, row_types - set(field_sets))
        field_sets = {**extra, **field_sets}
    return ResolutionInputs(
        field_sets=field_sets,
        relationship_types=relationship_types,
        relationship_catalog_authoritative=(scope != SCOPE_PLATFORM),
        known_workflow_ids=_known_workflow_ids(tenant_id),
        asset_predicate_fields=_asset_predicate_fields(tenant_id),
        geo_types=_geo_types(tenant_id),
    )


def _geo_types(tenant_id: str) -> frozenset[str] | None:
    """The entity types (SYSTEM + tenant) whose catalog row declares a ``geo_field``.

    The facts ENTITYVIEW-047 judges a relationship-sourced map against: a type with a
    geo display role is one whose instances the read plane projects a point for. Two
    partition reads, the same two the type catalog itself is built from. ``None`` when
    either read fails — a partial set would accuse a map whose counterparts sit in the
    partition that could not be read.
    """
    types: set[str] = set()
    for partition in {SYSTEM_TENANT_ID, tenant_id}:
        try:
            rows = _entity_repository.list_entity_types(partition)
        except Exception:  # noqa: BLE001 — an unreadable catalog skips the rule
            logger.warning(
                "Entity-type catalog unreadable; map-source rule skipped",
                extra={"tenant_id": tenant_id, "partition": partition},
                exc_info=True,
            )
            return None
        types.update(
            str(row.get("entity_type_id"))
            for row in rows
            if row.get("entity_type_id") and row.get("geo_field")
        )
    return frozenset(types)


def _known_workflow_ids(tenant_id: str) -> frozenset[str] | None:
    """The workflow ids ENTITYVIEW-027 may refute a reference against — always ``None``.

    ENTITYVIEW-027 asks "is this bound id absent from the set of workflows that exist",
    and that is the one workflow question the local projection cannot answer. It is fed
    by `media-lake.pipelines` lifecycle events with no backfill route (the pipelines
    domain has no internal IAM-authorized list route; its public list is JWT-capability
    gated, so a SigV4 service principal is denied — filed). An id the projection has
    never seen may exist perfectly well, so returning the accumulated ids would flag
    every workflow created before this worker deployed: the mass false-flag that
    `view_semantics.py`'s never-false-flag discipline exists to prevent.

    A completeness MARKER was tried and removed rather than fixed. It could only ever
    have meant "events have been flowing since the first sweep" while every consumer
    read it as "this is the whole set". See `domain/workflow_projection.py`.

    So the rule stays silent, deliberately and visibly, and the two workflow questions
    that CAN be answered soundly are answered elsewhere from positive evidence:

    * "was this bound id DELETED" — the drift plane, from a tombstone;
    * "does the tenant have ANY live workflow" — the context summary, Limit-bounded.

    Delegating to the domain's ``known_workflow_ids`` rather than returning a bare
    ``None`` keeps the seam typed and in one place: when the internal list route
    exists, that function starts returning a set and ``WORKFLOW_RULE_IS_ADVISORY``
    flips in the same change, with no edit here.
    """
    del tenant_id  # accepted so the signature survives the change that fills this in
    return known_workflow_ids(None)
