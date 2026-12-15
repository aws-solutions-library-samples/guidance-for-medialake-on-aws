"""Asset index document model — pure Python, no AWS imports.

Four-axis denormalised OpenSearch document: top-level asset facets +
nested representations -> components -> locations. No inventory_id.
"""

from dataclasses import dataclass, field


@dataclass
class AssetIndexDocument:
    """A single asset document for the OpenSearch assets index."""

    asset_id: str
    tenant_id: str
    title: str
    asset_type: str
    status: str
    connector_id: str | None = None
    #: Asset command revision and lifecycle facts (see domain/lifecycle.py).
    rev: int = 0
    hold_count: int = 0
    lifecycle_at: str | None = None
    #: ``descriptive.base`` description, denormalized (None when empty).
    description: str | None = None
    tags: list[str] = field(default_factory=list)
    #: Collections holding this asset or one of its segments, from the asset's local copy of
    #: the Collections item events (``shared_utilities.collection_membership``).
    collection_ids: list[str] = field(default_factory=list)
    projects: list[str] = field(default_factory=list)
    group_key: str | None = None
    effective_storage_class: str | None = None
    effective_storage_status: str | None = None
    #: ``online`` / ``nearline`` / ``offline``: the coldest storage tier of any current
    #: Location, derived by ``domain.storage_tier`` (never stored on the asset).
    storage_tier: str | None = None
    compliance_status: str = "unvalidated"
    # Denormalised search facets derived from the asset tree by the indexer
    # (best-effort; ``None``/empty when the source representation lacks the data):
    #   format         — sub-type: open format axis (mp4/jpg/dpx) of the primary component
    #   thumbnail_path — unsigned ``/media/thumb/{key}`` path for a managed thumbnail
    #   proxy_path     — unsigned ``/media/proxy/{key}`` path for the managed viewing proxy
    #   purposes       — union of representation purposes on the asset
    format: str | None = None
    thumbnail_path: str | None = None
    proxy_path: str | None = None
    purposes: list[str] = field(default_factory=list)
    #: Approved namespace metadata, keyed by namespace: ``{ns: {field: value}}``.
    #:
    #: The mapping declared a `metadata` object from the start and the document
    #: never populated it, so the block existed and was permanently empty. That is
    #: why the ~31 declared-only asset fields could not be BOUND at all rather than
    #: merely being unsearchable: `validate_binding` gate 3 requires a binding's
    #: physical target to exist in the projection mapping, and nothing was ever
    #: projected there to map.
    #:
    #: Keyed by namespace so two namespaces declaring the same field name cannot
    #: collide — `duration` means different things in different lanes.
    metadata: dict = field(default_factory=dict)
    #: Search facets OF the asset's original representation's provenance stamp
    #: (``shared_utilities.provenance.search_projection``): who/what made it — for a
    #: saved generation the provider, model (by its name when written), job and
    #: inline-prompt id. A projection, never a second record.
    provenance: dict = field(default_factory=dict)
    #: One member per active representation (``domain.representation_search``): ids,
    #: purposes, the card keys, and its technical shape with ``video`` flat and
    #: ``audio``/``text`` nested.
    representations: list[dict] = field(default_factory=list)
    #: Flat facet fields over the asset's active source renditions; the
    #: facet UI binds flat fields. ``audio_dialogue`` is ``True`` when any active
    #: representation declares dialogue on an audio channel, else ``None`` (one bucket).
    rendition_formats: list[str] = field(default_factory=list)
    rendition_codecs: list[str] = field(default_factory=list)
    rendition_resolutions: list[str] = field(default_factory=list)
    rendition_frame_rates: list[str] = field(default_factory=list)
    rendition_channels: list[int] = field(default_factory=list)
    rendition_bit_rates: list[int] = field(default_factory=list)
    rendition_count: int = 0
    audio_dialogue: bool | None = None
    relationships: list[dict] = field(default_factory=list)
    #: Entities this asset is linked to, DENORMALISED onto the document with provenance
    #: (0). ``entity_ids`` is the direct set plus one outgoing hop over any
    #: relationship type — what the profile filters on by default; the ``_direct`` pair is
    #: the asset's own links, for a profile that filters at ``linkDepth: direct``. Resolved
    #: by ``infra.entity_links``, shared with the segment indexer so both media projections
    #: agree. Kept separate from ``relationships`` (the raw edge list) so neither grows into
    #: the other's job.
    entity_ids: list[str] = field(default_factory=list)
    entity_ids_direct: list[str] = field(default_factory=list)
    entity_types: list[str] = field(default_factory=list)
    entity_types_direct: list[str] = field(default_factory=list)
    #: Names and aliases of the direct / related entities.
    entity_names: list[str] = field(default_factory=list)
    entity_names_related: list[str] = field(default_factory=list)
    created_by: str = ""
    created_at: str = ""
    updated_at: str = ""
    indexed_at: str = ""
    #: Which kind of thing this document is. Written on EVERY document even though
    #: each kind now has its own channel (`asset`, `segment`,
    #: `entity`), because a fused result set arrives at the client stripped of
    #: its origin index: a row a renderer cannot classify is a row it cannot draw.
    #: It was introduced for the unified `content-search` index, where assets and
    #: moments shared one mapping; the split removed the need to *disambiguate within
    #: an index* and left the need to *self-describe on the wire*.
    document_kind: str = "asset"
    #: A GLOBALLY unique sort tiebreak, and the document's own id.
    #:
    #: `asset_id` is not unique in this index — one asset and its forty segments all
    #: carry the same one — so a `search_after` cursor tiebroken on it is
    #: non-deterministic and pages repeat or skip rows.
    doc_id: str = ""
    #: The reserved access envelope — WRITTEN, never filtered on in V1.
    #:
    #: Asset documents carried no `access` at all while segment documents carried one,
    #: so in the unified index the two kinds disagreed about a field the mapping
    #: declares on both. The envelope is the forward-compatibility surface for
    #: per-document authorization: `ENFORCED_ACCESS_DIMENSIONS` in the search domain
    #: is the only thing the query builder consults, which is what stops an empty
    #: envelope from reading as "authorized".
    #:
    #: Populated with the dimensions the MAPPING declares, not with a convenient
    #: subset. `space_ids` and `policy_version` are deliberately absent: no space
    #: concept exists on an asset today and no policy engine stamps a version, and
    #: writing a placeholder would make an unimplemented dimension look populated.
    access: dict = field(default_factory=dict)
    #: A live-source asset's media timeline (``domain.media_timeline.search_projection``):
    #: ``liveness`` is ``live`` while open, ``complete`` once ended. ``None`` for every
    #: other asset. Stored in ``_source`` for display, not mapped: search returns it
    #: with every asset hit (``ALWAYS_INCLUDED``) so a card can draw its Live badge.
    media_timeline: dict | None = None
    #: ``live`` while that timeline is open, else ``None`` (not indexed): the mapped
    #: field behind the Live facet. Complete is every asset's default, so it has no value.
    live_state: str | None = None
    #: Where the asset was copied from, for display (``domain.source_facts.search_projection``):
    #: system, file id, version, name, path, owner, dates, description and the removed
    #: mark. ``None`` for an asset not copied from another system. Stored in ``_source``,
    #: not mapped; the two fields below are the mapped, filterable parts.
    source: dict | None = None
    #: The source system (``box``), mapped as a keyword: the facet behind "from <system>".
    source_system: str | None = None
    #: ``True`` once the source removed the file; ``None`` (not indexed) otherwise.
    removed_at_source: bool | None = None
