"""Capabilities document assembly.

Pure functions that build the per-tenant capabilities document — the single
introspection contract served from ``GET /v1/schemas/capabilities`` (intrinsic
variant). Consumers (mention composer, agents-service, UI) never re-derive
capabilities from raw schema records; they read this document.

Contract summary:

- ``resolvableTypes`` enumerates every ACTIVE entity type (system + tenant,
  tenant winning on name collision) plus the resource families ``asset`` and
  (dormant) ``collection``.
- Each type carries ``kind``, ``displayName`` / ``pluralDisplayName``,
  ``displayField`` (from presentation.titleField, fallback ``"name"``),
  ``defaultKeyPolicy``, ``resolver`` (from the constants registry — never
  hardcoded per type), and ``keys`` — where each key carries the capability
  tuple ``{match, editable, searchable, filterable, sortable, type}``.
- Deprecated types stay listed and flagged ``deprecated: true`` (existing
  data keeps working — SCHEMA-017). Archived types drop from the document
  entirely (projection consistency).
- ``grammar`` block: single ``#`` sigil, pattern ``#{type}:{key}:{value}``,
  quoted values, ``omittedKey`` → ``defaultKeyPolicy``. (``#`` resolves an
  entity identity; ``@`` is the search service's metadata-value sigil and is
  not this document's concern — see {@link GRAMMAR_BLOCK}.)
- **Data-leak guard**: the document is structural only — never carries enum
  ``allowedValues``, no data-bearing defaults, no field values.
- **Terminology guard**: "resolvable types" / "mention targets" —
  NEVER "namespaces" (reserved for the metadata-versioning NAMESPACE record).

**Asset family = intrinsic kernel PLUS block fields.** The ``asset``
resource family's keys are ``_ASSET_INTRINSIC_KEYS`` — index-native columns that exist
whatever any block declares — **plus one entry per resolved field**, derived exactly as
entity and collection families already derive.

This **deliberately reverses** the previous rule, which said the asset keys "must NOT
change with schema flags". That rule produced a specific daily
failure: a tenant who added ``sampleRate`` to an asset block could filter and facet on
it in search and could **not** write ``#asset:sampleRate:48000``. The mention grammar was
the only surface in the product unable to see the tenant's own metadata.

The *intended* divergence was between the **mention contract** and **search exposure** —
search is decided by a tenant's search profile and its enabled fields, and that remains
true. What was not intended was being unable to address a field that demonstrably exists.
So the two surfaces still differ in *what they grant*; they no longer differ in *what can
be named*.

Consequently the cross-projection derivability guarantee is **no longer re-scoped
to entity types only** — the asset family is now derived from the same compiled truth.
Consumers must tolerate a **growing** key set.

"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from domain.capability import (
    default_keyword_eligible_for_type,
    default_match_strategies_for_type,
    default_operators_for_type,
)
from domain.hashing import canonical_hash

__all__ = [
    "CapabilityField",
    "SchemaCapabilitiesPort",
    "build_capabilities_document",
    "compute_document_hash",
    "GRAMMAR_BLOCK",
]


@dataclass(frozen=True)
class CapabilityField:
    """One field's capability tuple, as a block major resolves it.

    The compiled artifact's ``x-medialake-capabilities`` entry, read by name. The search
    eligibility half of a key entry is derived from these flags (``_search_capability_entry``),
    so nothing beyond them is stored.
    """

    name: str
    field_type: str
    editable: bool = False
    searchable: bool = False
    filterable: bool = False
    sortable: bool = False
    match_strategies: tuple[str, ...] = field(default_factory=tuple)


# The mention grammar. Single `#` sigil for every
# mention type — the type token disambiguates. Quoted values allow spaces;
# ``omittedKey`` falls back to the type's ``defaultKeyPolicy`` (ordered,
# first-match-wins).
#
# **`#`, not `@`.** The sigil moved because the product now uses two token
# sigils with two different operations, and one sigil cannot mean both:
#
#   ``#`` → resolve an ENTITY IDENTITY (this document's ``resolvableTypes``,
#           via each type's ``resolver``) — a person, a collection, an asset.
#   ``@`` → match a metadata VALUE on a search field (the search service's
#           ``POST /search/suggestions`` over a profile's suggestible fields).
#
# Those differ in latency, in failure mode and in suggestion source, so they
# read as different tokens. `#` carries the established convention for a named
# thing with identity (GitHub ``#123``, Linear, Slack ``#channel``).
#
# Nothing needs to parse the historical ``@`` form: the chat composer is the
# only mention consumer, and persisted message text is rendered as markdown
# without mention parsing — a pre-migration ``@person:name:Tom`` in history
# rendered as literal text before this change and still does.
GRAMMAR_BLOCK: dict[str, str] = {
    "sigil": "#",
    "pattern": "#{type}:{key}:{value}",
    "quoting": "double-quotes for values with spaces",
    "omittedKey": "type.defaultKeyPolicy (ordered, first match wins)",
}


# Kind labels + resolver map — mirrored from infra/constants (domain code is
# a leaf and cannot import CDK constants; the parity is asserted in tests).
# See infra/constants/_services/schema.py::SchemaService.ResolverRoutes.
_KIND_ENTITY_TYPE = "entityType"
_KIND_RESOURCE_FAMILY = "resourceFamily"

# Division of labor: template = candidate retrieval (free-text); the composer
# verifies the matched key's field equality client-side — never a silent
# first-hit guess. The ``{key}`` placeholder is deliberately absent: the
# consumer endpoints (``GET /entities`` ``q``/``type``, ``GET /search`` ``q``)
# do free-text/multi-field matching, so per-key precision is enforced by the
# frontend match verification, not by a ``{key}={value}`` query param the
# endpoints do not accept.
_RESOLVER_ROUTES: dict[str, dict[str, str] | None] = {
    _KIND_ENTITY_TYPE: {
        "service": "entity",
        "endpointTemplate": "entities?type={type}&q={value}",
    },
    "asset": {
        "service": "search",
        "endpointTemplate": "search?q={value}",
    },
    "collection": None,  # defined-but-dormant (AD addendum)
}


class SchemaCapabilitiesPort(Protocol):
    """Repository port for capabilities-document assembly (dependency inversion).

    Domain code never imports the repo directly. The capabilities route adapts the
    block records to this Protocol and builds the document on every read.
    """

    def list_active_entity_types(self, tenant_id: str) -> list[dict[str, Any]]:
        """Return every entity type visible to *tenant_id*: its ``scope=entity`` blocks.

        The result must include BOTH the tenant's own entity blocks AND the system
        catalog's — with tenant-owned entries winning on name collision. Each item must
        expose: ``schema_id`` (the block id), ``name`` (the bare type id),
        ``display_name``, ``schema_status``, ``active_majors`` (the resolvable major, or
        empty), ``presentation`` (nullable), ``default_key_policy`` (list), ``tenant_id``.

        Only status ``active`` and ``deprecated`` blocks are returned; ``archived`` ones
        drop from the document.
        """
        ...

    def resolve_fields(
        self,
        schema_id: str,
        major: int,
        tenant_id: str,
    ) -> list[CapabilityField]:
        """The capability tuples of one entity block at *major*, in member order."""
        ...


# ---------------------------------------------------------------------------
# Per-field capability mapping
# ---------------------------------------------------------------------------


def _wire_type_for_field(rf: CapabilityField) -> str:
    """Return the wire ``type`` string for a resolved field.

    Contract booleans travel next to a canonical type name so consumers can
    render a type-aware input control without a second Schema call. The
    mapping preserves ``enum`` as a distinct wire type (the enum discriminant
    matters to consumers) but NEVER emits ``allowedValues`` — value lists are
    a data-leak vector.
    """
    return rf.field_type or "string"


def _key_entry(rf: CapabilityField) -> dict[str, Any]:
    """Build a per-field capability entry for the ``keys`` map.

    Emits ``{match, editable, searchable, filterable, sortable, type}`` —
    the capability tuple derived from the resolved artifact (block configs
    respected, floors already applied by the resolver).

    No values. No enum ``allowedValues``. No defaults. Structural only.
    """
    # ``match_strategies`` on the resolved artifact is authoritative; the
    # resolver has already filled type-aware defaults when the payload
    # omitted the list. We only re-fill here as a defensive belt-and-braces
    # in case a caller synthesized a CapabilityField with an empty list.
    strategies = list(rf.match_strategies or ())
    if not strategies:
        strategies = default_match_strategies_for_type(rf.field_type, rf.name)

    return {
        "match": strategies,
        "editable": bool(rf.editable),
        "searchable": bool(rf.searchable),
        "filterable": bool(rf.filterable),
        "sortable": bool(rf.sortable),
        "type": _wire_type_for_field(rf),
        # Search capabilities — the declared ceiling a Search
        # Profile may narrow. Still structural only: no values, no allowedValues,
        # no defaults. A capability here is eligibility, not a query grant.
        #
        # Defaults are re-derived from the spine for the same defensive reason as
        # ``match`` above: a caller may synthesize a CapabilityField directly,
        # bypassing the resolver that normally fills them. Deriving in both places
        # is what keeps the two vocabularies from disagreeing.
        **_search_capability_entry(rf),
    }


def _search_capability_entry(rf: CapabilityField) -> dict[str, Any]:
    """The search-capability half of a key entry, spine-derived when unset."""
    searchable = bool(rf.searchable)
    filterable = bool(rf.filterable)

    keyword_eligible = getattr(rf, "keyword_eligible", "none")
    if not searchable:
        keyword_eligible = "none"
    elif keyword_eligible == "none":
        keyword_eligible = default_keyword_eligible_for_type(rf.field_type, searchable=True)

    operators = list(getattr(rf, "allowed_operators", ()) or [])
    if not operators:
        operators = list(default_operators_for_type(rf.field_type))

    # `facet`/`inlineFilter` track `filterable` exactly, matching
    # ``FieldDefinition._validate_search_capabilities``. A dataclass default of
    # False is indistinguishable from an explicit False, so deriving from the
    # spine is the only way both sites can agree. Narrowing a facet off a
    # filterable field is a SEARCH PROFILE decision, not a schema one.
    return {
        "keywordEligible": keyword_eligible,
        "facetEligible": filterable,
        "inlineFilterEligible": filterable,
        "valueSuggestEligible": filterable and bool(getattr(rf, "value_suggest_eligible", False)),
        "resultReturnEligible": getattr(rf, "result_return_eligible", "always"),
        "allowedOperators": operators,
    }


def _intrinsic_id_key_entry() -> dict[str, Any]:
    """Return the intrinsic ``id`` key entry (always present on every type).

    ``id`` is the platform-issued identifier; consumers can always mention
    an instance by id (``#person:id:sch-…``). It is exact-match only,
    filterable, never editable, never sortable — a stable structural key.
    """
    return {
        "match": ["exact"],
        "editable": False,
        "searchable": False,
        "filterable": True,
        "sortable": False,
        "type": "string",
    }


# ---------------------------------------------------------------------------
# Per-type block
# ---------------------------------------------------------------------------


def _build_entity_type_entry(
    definition: dict[str, Any],
    resolved_fields: list[CapabilityField],
) -> dict[str, Any]:
    """Compose one ``resolvableTypes[<name>]`` block for an entity-type.

    Reads:
    - definition.name — the resolvable-type token used in the mention grammar
      (e.g. ``#person:…``).
    - definition.display_name / presentation.plural_display_name — labels.
    - the field that holds the title job (event key ``title_field``) — fallback to ``"name"``.
    - default_key_policy — ordered fallback key list.
    - schema_status — dropped upstream if ``archived``; ``deprecated`` flag
      surfaces here (projection consistency).
    """
    name = definition.get("name", "")
    display_name = definition.get("display_name") or name

    presentation = definition.get("presentation") or {}
    plural = presentation.get("plural_display_name") or presentation.get("pluralDisplayName")
    title_field = presentation.get("title_field") or presentation.get("titleField") or "name"
    default_key_policy = list(definition.get("default_key_policy") or [])

    # Compose the keys map — start with the intrinsic ``id`` key, then add
    # every resolved field. Field name collisions with ``id`` are impossible
    # in the resolver (id is not a resolved field) — but if a schema author
    # named a field ``id``, the resolved-field entry OVERRIDES the intrinsic
    # so the compiled capability truth wins.
    keys: dict[str, Any] = {"id": _intrinsic_id_key_entry()}
    for rf in resolved_fields:
        keys[rf.name] = _key_entry(rf)

    entry: dict[str, Any] = {
        "kind": _KIND_ENTITY_TYPE,
        "displayName": display_name,
        "displayField": title_field,
        "defaultKeyPolicy": default_key_policy,
        "resolver": _resolver_for_kind(_KIND_ENTITY_TYPE, name),
        "keys": keys,
    }
    if plural:
        entry["pluralDisplayName"] = plural

    # Deprecated types stay listed (data keeps working per SCHEMA-017) but
    # carry the flag so consumers can render them as read-only in mention UI.
    if definition.get("schema_status") == "deprecated":
        entry["deprecated"] = True

    return entry


def _build_resource_family_entry(
    kind_key: str,
    *,
    display_name: str,
    display_field: str,
    default_key_policy: list[str],
    keys: dict[str, Any],
    plural_display_name: str | None = None,
    dormant: bool = False,
) -> dict[str, Any]:
    """Compose a ``resolvableTypes[<name>]`` block for a resource family.

    Resource families (``asset``, ``collection``) are the built-in kinds that
    do not derive from an entity-type registry row. Their capability tuples
    are fixed by the platform — the document lists
    them so agents/UI can render `#asset:…` mentions off the same contract.

    ``dormant=True`` marks a defined-but-unbacked family (``collection``
    until the collections workstream lands) — the resolver block is ``None``
    so consumers can render "defined-but-dormant" without exposing an
    unbacked endpoint.
    """
    entry: dict[str, Any] = {
        "kind": _KIND_RESOURCE_FAMILY,
        "displayName": display_name,
        "displayField": display_field,
        "defaultKeyPolicy": default_key_policy,
        "resolver": _resolver_for_kind(kind_key, kind_key),
        "keys": keys,
    }
    if plural_display_name:
        entry["pluralDisplayName"] = plural_display_name
    if dormant:
        entry["dormant"] = True
    return entry


def _resolver_for_kind(kind_key: str, type_name: str) -> dict[str, str] | None:
    """Look up the resolver block for a kind + fill the ``{type}`` slot.

    Returns ``None`` for dormant kinds (``collection``) — the caller emits
    ``resolver: null``. Never invents a route; unknown keys raise (registry-
    driven, per the Tech Plan resolver-routing convention).
    """
    route = _RESOLVER_ROUTES.get(kind_key)
    if route is None:
        return None
    return {
        "service": route["service"],
        "endpointTemplate": route["endpointTemplate"].replace("{type}", type_name),
    }


# ---------------------------------------------------------------------------
# Built-in resource-family capability tuples
# ---------------------------------------------------------------------------
# Structural only — no enum values, no data. Matches exactly.

#: The **intrinsic** asset keys — index-native columns that exist whatever any block
#: declares. They are the kernel of the asset family, not the whole of it.
#:
#: **This map deliberately broke the "must NOT change with schema flags" rule** that
#: previously governed this map. See :func:`build_asset_family_keys` for the reasoning;
#: the short version is that a fixed five-key family made a tenant's own metadata
#: unaddressable by mention while being perfectly addressable by search, and a contract
#: that cannot name a tenant's fields is not a contract they can use.
_ASSET_INTRINSIC_KEYS: dict[str, dict[str, Any]] = {
    "id": {
        "match": ["exact"],
        "editable": False,
        "searchable": False,
        "filterable": True,
        "sortable": False,
        "type": "string",
    },
    "type": {
        "match": ["exact"],
        "editable": False,
        "searchable": False,
        "filterable": True,
        "sortable": True,
        "type": "enum",
    },
    "externalId": {
        "match": ["exact"],
        "editable": True,
        "searchable": False,
        "filterable": True,
        "sortable": False,
        "type": "string",
    },
    "title": {
        "match": ["prefix", "semantic"],
        "editable": True,
        "searchable": True,
        "filterable": False,
        "sortable": True,
        "type": "string",
    },
    "filename": {
        "match": ["exact", "prefix"],
        "editable": False,
        "searchable": True,
        "filterable": False,
        "sortable": True,
        "type": "string",
    },
    # The asset's content hash is addressable because "find me the
    # asset with this digest" is the question a duplicate investigation starts from, and
    # it was previously answerable only by search. Not editable and not searchable: it
    # is derived from the bytes, and free-text over a hex digest matches nothing useful.
    "contentHash": {
        "match": ["exact"],
        "editable": False,
        "searchable": False,
        "filterable": True,
        "sortable": False,
        "type": "string",
    },
}

#: Backwards-compatible alias. Kept because the name appears in tests and docs, and
#: renaming it in the same change that alters its meaning would make the diff read as a
#: rename when it is a semantic change.
_ASSET_KEYS = _ASSET_INTRINSIC_KEYS


def build_asset_family_keys(
    resolved_fields: list[CapabilityField] | None = None,
) -> dict[str, dict[str, Any]]:
    """The asset family's ``keys`` map: intrinsic columns **plus** block fields.

    **This deliberately breaks the rule the module docstring used to state** — that the
    asset keys "must NOT change with schema flags". That rule produced a specific,
    daily failure: a tenant who added ``sampleRate`` to an asset block could filter and
    facet on it in search, and could not write ``#asset:sampleRate:48000``. The mention
    grammar was the only surface in the product that could not see the tenant's own
    metadata. Divergence between *mention* and *search* was the design; being unable to
    address a field that demonstrably exists was not a considered consequence of it.

    So the asset family now derives like entity and collection families already do:
    intrinsic keys first, then one entry per resolved field.

    **Consumers must tolerate a growing key set.** That is the substantive contract
    change and it is one-directional — keys appear as blocks are published, and a consumer
    that enumerates the five it remembers will silently ignore the rest rather than
    fail.

    A resolved field named after an intrinsic key **overrides** it, matching
    :func:`_build_entity_type_entry`'s rule: the compiled capability truth wins.
    Silently keeping the intrinsic would mean the document describes a field the
    artifact does not have.
    """
    keys: dict[str, dict[str, Any]] = {
        name: dict(entry) for name, entry in _ASSET_INTRINSIC_KEYS.items()
    }
    for rf in resolved_fields or ():
        keys[rf.name] = _key_entry(rf)
    return keys


def _build_asset_family_entry(
    resolved_fields: list[CapabilityField] | None = None,
) -> dict[str, Any]:
    return _build_resource_family_entry(
        "asset",
        display_name="Asset",
        plural_display_name="Assets",
        display_field="title",
        default_key_policy=["title"],
        keys=build_asset_family_keys(resolved_fields),
    )


def _build_representation_family_entry(fields: list[CapabilityField]) -> dict[str, Any]:
    """The ``representation`` resource family: a rendition's own metadata fields.

    No resolver: a representation is reached through its asset, not resolved by value.
    """
    keys: dict[str, Any] = {"id": _intrinsic_id_key_entry()}
    for rf in fields:
        keys[rf.name] = _key_entry(rf)
    return _build_resource_family_entry(
        "representation",
        display_name="Representation",
        plural_display_name="Representations",
        display_field="id",
        default_key_policy=["id"],
        keys=keys,
    )


def _build_collection_family_entry() -> dict[str, Any]:
    """The ``collection`` resource family — defined but dormant.

    Listed so the mention grammar is complete against the future contract;
    the resolver block is ``None`` so consumers cannot mint an unbacked
    request. Ships with only the intrinsic ``id`` key + a display
    field placeholder until the collections workstream defines the shape.
    """
    return _build_resource_family_entry(
        "collection",
        display_name="Collection",
        plural_display_name="Collections",
        display_field="title",
        default_key_policy=["title"],
        keys={"id": _intrinsic_id_key_entry()},
        dormant=True,
    )


# ---------------------------------------------------------------------------
# Document assembly
# ---------------------------------------------------------------------------


def _select_latest_active_major(definition: dict[str, Any]) -> int | None:
    """Return the highest active major, or None when no published version."""
    active = definition.get("active_majors") or []
    if not active:
        return None
    try:
        return max(int(m) for m in active)
    except (TypeError, ValueError):
        return None


def _dedupe_by_name_tenant_wins(
    definitions: list[dict[str, Any]],
    system_tenant_id: str,
) -> list[dict[str, Any]]:
    """Collapse system + tenant entity types to one per name; tenant wins.

    Definitions with ``tenant_id != system_tenant_id`` are treated as tenant
    entries and shadow any system entry with the same ``name`` (the platform's
    tenant-override contract, mirrored in the seeded catalog's shadowing
    behavior). System entries fill in only where the tenant has no override.
    """
    by_name: dict[str, dict[str, Any]] = {}
    # First pass: system entries — they fill baselines.
    for d in definitions:
        if d.get("tenant_id") == system_tenant_id:
            by_name[d.get("name", "")] = d
    # Second pass: tenant entries — they win on collision.
    for d in definitions:
        if d.get("tenant_id") != system_tenant_id:
            by_name[d.get("name", "")] = d
    return [by_name[k] for k in sorted(by_name)]


def build_capabilities_document(
    tenant_id: str,
    port: SchemaCapabilitiesPort,
    *,
    system_tenant_id: str = "SYSTEM",
    include_dormant_collection: bool = True,
    media_type: str | None = None,
    purpose: str | None = None,
) -> dict[str, Any]:
    """Assemble the intrinsic capabilities document for one tenant.

    Pure function: reads through the ``port`` protocol only. No AWS imports,
    no side effects, no HTTP. Deterministic across calls with the same input.

    ``media_type`` and ``purpose`` narrow the asset and representation families to the
    blocks that apply to them (a block's ``applies_to`` setting). Without either, the
    families are the union over every block, which is what the existing readers see.

    The output shape matches exactly:
        {
            "resolvableTypes": {<name>: {kind, displayName, ..., keys}},
            "grammar": {"sigil": "#", ...},
        }

    Data-leak guard: enum ``allowedValues`` and every field default value are
    filtered upstream (:func:`_key_entry` never reads them). A schema whose
    resolved fields include ``constraints={"allowedValues": [...]}`` MUST NOT
    leak the values through this document.
    """
    entity_types_raw = port.list_active_entity_types(tenant_id)

    # Filter out archived records — they drop from the document (projection consistency).
    entity_types_kept: list[dict[str, Any]] = [
        d for d in entity_types_raw if d.get("schema_status") in ("active", "deprecated")
    ]

    # Collapse tenant + system into one entry per name (tenant wins).
    deduped = _dedupe_by_name_tenant_wins(entity_types_kept, system_tenant_id)

    resolvable: dict[str, dict[str, Any]] = {}

    for definition in deduped:
        major = _select_latest_active_major(definition)
        if major is None:
            # No published version yet — resolver has nothing to compose. We
            # still list the type so its display metadata is visible, but the
            # keys map only carries the intrinsic ``id`` key.
            resolvable[definition.get("name", "")] = _build_entity_type_entry(
                definition, resolved_fields=[]
            )
            continue

        # Resolve the effective field set for the selected major. System-
        # seeded definitions carry ``tenant_id=SYSTEM``; the port routes
        # SYSTEM lookups to the shared ``SYSTEM#SCHEMAS`` partition (the
        # repository partition-routing already keys on ``tenant_id`` /
        # ``origin``). Tenant-owned definitions resolve under the caller's
        # tenant so shadow floors apply.
        resolving_tenant = definition.get("tenant_id") or tenant_id
        try:
            resolved_fields = port.resolve_fields(
                schema_id=definition.get("schema_id", ""),
                major=int(major),
                tenant_id=resolving_tenant,
            )
        except Exception:  # pragma: no cover — resolver guards raise typed errors
            # A single broken schema must not sink the whole document
            # (idempotent rebuild — one bad type degrades to "listed
            # with intrinsic id only", the projection worker's caller logs
            # and moves on). Never leaks resolver internals to the wire.
            resolved_fields = []

        resolvable[definition.get("name", "")] = _build_entity_type_entry(
            definition, resolved_fields
        )

    # Built-in resource families — always present.
    #
    # The asset family's keys are intrinsic columns PLUS the fields of the asset blocks that
    # apply (the route's adapter filters by each block's `applies_to`). `resolve_asset_fields`
    # is an OPTIONAL port method so a port that has no blocks to offer (a test double, an
    # empty catalog) degrades the family to its intrinsic kernel rather than failing.
    asset_fields: list[CapabilityField] = []
    resolve_asset = getattr(port, "resolve_asset_fields", None)
    if callable(resolve_asset):
        try:
            asset_fields = list(
                resolve_asset(tenant_id, media_type=media_type)
                if media_type is not None
                else resolve_asset(tenant_id)
            )
        except Exception:  # pragma: no cover — same degradation rule as entity types
            # One broken block must not sink the whole document. The asset family
            # falls back to its intrinsic kernel, which is always addressable.
            asset_fields = []
    resolvable["asset"] = _build_asset_family_entry(asset_fields)
    # The representation family: the fields of representation-scope blocks. Omitted when the
    # tenant has no representation blocks, so a catalog without facets keeps the document's shape.
    resolve_representation = getattr(port, "resolve_representation_fields", None)
    if callable(resolve_representation):
        representation_fields = list(
            resolve_representation(tenant_id, media_type=media_type, purpose=purpose)
            if media_type is not None or purpose is not None
            else resolve_representation(tenant_id)
        )
        if representation_fields:
            resolvable["representation"] = _build_representation_family_entry(representation_fields)
    if include_dormant_collection:
        resolvable["collection"] = _build_collection_family_entry()

    return {
        "resolvableTypes": resolvable,
        "grammar": dict(GRAMMAR_BLOCK),
    }


# ---------------------------------------------------------------------------
# Content hash (ETag input) — intrinsic-only variant
# ---------------------------------------------------------------------------


def compute_document_hash(document: dict[str, Any], tenant_id: str) -> str:
    """Compute the ETag content hash for the intrinsic document.

    Tenant identity is baked into the hash input so two tenants can never
    share an ETag — even if their documents happen to serialize identically
    (an all-system-defaults tenant with no overrides). SHA-256 of the
    canonicalized JSON (sorted keys, no whitespace) prefixed by the tenant id.
    """
    return canonical_hash(document, prefix=f"{tenant_id}\n")
