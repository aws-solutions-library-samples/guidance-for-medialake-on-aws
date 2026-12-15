"""Segment index document model — pure Python, no AWS imports.

A segment document has two halves:

* a fixed **display projection** every segment carries whatever its lane's schema —
  ``label``, ``notes``, ``speaker``, ``confidence`` — read by the result list, the
  moment merge and the rerank spine. These four are platform conventions the seeded
  Markers template and every seeded lane share; a lane that declares none of them simply
  omits them;
* the lane's **whole validated payload under ``metadata.{namespace}``**, which is where
  queries address a field. Schema derives each published block major's mapping as
  ``metadata.{namespace}.{field}`` (``mapping_for_block_major``), Search applies it to
  the segment projection (``apply_block_mapping`` with ``plane == "segment"``), and the
  query builder resolves a field id to that path through ``FieldBinding``. So a
  tenant-authored lane's filterable field is queryable the moment its mapping is
  VERIFIED — no code change, no per-lane tuple to extend.

What this replaces: a literal ``PAYLOAD_FIELDS`` tuple and one dataclass attribute per
seeded field, which had to be edited in lockstep for every new lane and whose failure
mode (a key promoted without an attribute) raised in the Powertools batch and stopped
every lane indexing. There is nothing left to forget.

Payload nesting is FLAT — ``metadata.<ns>.label``, not ``metadata.<ns>.<something>.label``.
"""

from dataclasses import dataclass, field
from typing import Any

#: The ``document_kind`` every row this writer produces carries.
#:
#: Duplicated rather than imported: this worker lives in the assets domain and must not
#: import from the search domain. Mirrors ``shared_utilities.content_indexes.DocumentKind``.
DOCUMENT_KIND_SEGMENT = "segment"


@dataclass
class SegmentIndexDocument:
    """One retrieval unit of one chunk of a lane (live-source-read-efficiency).

    The identity block is the projection key: tenant + asset + namespace [+ mount_path
    + relationship_id] + chunk_start_ms + unit id. Production is one item per chunk, so
    the chunk is the unit of re-projection and its ``rev`` versions the documents.
    """

    # ---- Identity / projection key ----
    tenant_id: str
    asset_id: str
    segment_id: str
    namespace: str
    #: The chunk of the lane the unit lives in (absolute ms of its start) and the
    #: chunk's change counter when it was projected — the document's version
    #: (``external_gte``), so a stale re-projection can never overwrite a newer one.
    chunk_start_ms: int
    chunk_rev: int

    #: The kind discriminator, on every document of every kind. Assets, segments and
    #: entities share the search vocabulary, so without it a kind-scoped query
    #: matches everything.
    #:
    #: Always ``segment`` from this writer: every row it produces is a segment,
    #: whatever grain the namespace's granularity policy emitted it at. The grain
    #: is a property of the lane, recorded in ``granularity``, not a separate kind
    #: — a caller asking for "the utterance, not the window" was asking about a
    #: chunking policy, which is the lane's decision at publish time.
    document_kind: str = DOCUMENT_KIND_SEGMENT

    # ---- Granularity provenance ----
    #: The source facts this unit covers. The ONLY route from a matched unit
    #: back to the exact member intervals inside it, which is what turns a keyword
    #: hit into in/out points.
    source_segment_ids: list[str] | None = None
    #: Which policy version built this unit. Read on a hit, never queried — mapped
    #: ``enabled: false`` so it costs no field-limit budget on a shared index.
    granularity: dict[str, Any] | None = None
    #: The unit's phrase surface: own concatenated text plus forward padding.
    #:
    #: Separate from the scored text fields on purpose. Padding must be matchable by a
    #: phrase that straddles a unit boundary, and must NOT raise the unit's term scores
    #: — a padded word is in the next unit, not this one. Feeding the spine from here
    #: rather than from ``label`` is what keeps each segment word in the spine once.
    phrase_text: str | None = None
    #: One entry per source fact behind this unit, with its own interval. The
    #: drill-down payload, so a unit hit resolves to exact in/out points without a
    #: table read. Rides ``_source`` unindexed.
    members: list[dict[str, Any]] | None = None

    # ---- Time ----
    #: Derived milliseconds, for range queries and sorting. The OTIO ``time_range``
    #: is authoritative and rides ``_source`` only (mapped ``enabled: false``), so
    #: these are convenience projections, never the source of truth.
    start_ms: int | None = None
    end_ms: int | None = None
    time_range: dict[str, Any] | None = None

    # ---- Display projection (every lane; see module docstring) ----
    #: The row's primary text — a transcript line, a story headline, a marker label.
    label: str | None = None
    notes: str | None = None
    confidence: float | None = None
    #: A provider-scoped label (e.g. ``speaker_0``), never an entity reference.
    speaker: str | None = None

    # ---- Denormalised asset facets ----
    #: So a segment hit can be filtered or grouped without a join back to the
    #: asset index.
    asset_type: str | None = None
    #: The owning asset's lifecycle status, under the SAME name the asset document
    #: uses — not ``asset_status``.
    #:
    #: The two planes now share one index, and the query builder's mandatory
    #: lifecycle exclusion is a ``must_not`` on ``status``. Under ``dynamic: false``
    #: a ``must_not`` on a field the document lacks excludes nothing, so a segment
    #: named its status ``asset_status`` would sail straight through the filter its
    #: own asset obeys: trash an asset and it vanishes while all of its moments stay
    #: searchable. Nothing errors, and the moments look like a segment-lane bug.
    status: str | None = None
    #: The owning asset's search sequence when this segment was projected.
    asset_doc_seq: int | None = None
    asset_title: str | None = None
    #: The collections holding the owning asset or any of its segments (the asset's
    #: local copy of the Collections item events), so a collection filter finds moments.
    collection_ids: list[str] = field(default_factory=list)
    #: The owning asset's entity links, with provenance — the SAME four fields the asset
    #: document carries, from the same resolver (``infra.entity_links``, 0).
    #: A segment is about what its asset is about, so an entity filter narrows moments
    #: exactly as it narrows assets; without these the segment lane compiled `match_none`
    #: for every entity filter and the plan did not say so.
    entity_ids: list[str] = field(default_factory=list)
    entity_ids_direct: list[str] = field(default_factory=list)
    entity_types: list[str] = field(default_factory=list)
    entity_types_direct: list[str] = field(default_factory=list)
    #: Names and aliases of the direct / related entities.
    entity_names: list[str] = field(default_factory=list)
    entity_names_related: list[str] = field(default_factory=list)
    #: The entities THIS segment holds, unlike the asset-level fields above (agent graph
    #: search). ``segment_entity_evidence`` is ``"<kind>:<entityId>"`` with kind
    #: appearance / speaker / mention, so a query can ask for a kind; the detail rows
    #: (``{entityId, kind, source}``) are stored for explanation, not indexed. Resolved
    #: by ``infra.segment_evidence``.
    segment_entity_ids: list[str] = field(default_factory=list)
    segment_entity_evidence: list[str] = field(default_factory=list)
    segment_entity_evidence_detail: list[dict] = field(default_factory=list)

    #: WHICH LANE this segment belongs to.
    #:
    #: Two mounts of one block share a namespace, so `namespace` alone cannot
    #: distinguish an ASR lane from a human-authored one. Written as a field, not
    #: only folded into `doc_id`, because `doc_id` is opaque to a query: a
    #: lane-scoped filter needs something to filter ON.
    #:
    #: `None` for a row written with no mount context, and omitted from the
    #: document entirely in that case — a filter on a missing field matches
    #: nothing, so a lane filter never sweeps in pre-A1 rows.
    mount_path: str | None = None

    #: WHICH EDGE these spans hang off, for a relationship-scoped lane.
    #:
    #: Two edges from one asset — two licence contracts to different distributors —
    #: carry spans in the same namespace on the same asset, so without the edge the
    #: two lanes' documents collide and the second silently replaces the first.
    #: `None` for an asset-scoped lane, which is every lane today.
    relationship_id: str | None = None

    # ---- Envelopes ----
    metadata: dict[str, Any] = field(default_factory=dict)
    access: dict[str, Any] = field(default_factory=dict)
    provenance: dict[str, Any] = field(default_factory=dict)
    indexed_at: str = ""
    #: A GLOBALLY unique sort tiebreak, mirroring the document id.
    #:
    #: `asset_id` is not unique in the unified index — one asset and all of its
    #: segments carry the same one — so a `search_after` cursor tiebroken on it is
    #: non-deterministic and pages repeat or skip rows. Written as a FIELD because a
    #: tiebreak on `_id` cannot be returned in `sort`, so the cursor could not carry it.
    doc_id: str = ""


#: The four payload keys mirrored to top-level DISPLAY columns on every segment document.
#: Not a queryable surface: a query addresses a field at ``metadata.{namespace}.{field}``
#: through its block binding. Mirrored because the result list, the moment merge
#: (``_CONTRIBUTOR_FIELDS``) and the rerank spine read them without knowing the lane.
DISPLAY_FIELDS: tuple[str, ...] = ("label", "notes", "confidence", "speaker")
