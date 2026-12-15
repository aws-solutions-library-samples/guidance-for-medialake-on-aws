"""Vector index physical shapes — names, mapping bodies, document ids, declarations.

**Stdlib only, and deliberately free of sibling imports** so CDK can execute this module at
synth time via ``spec_from_file_location``. In particular this module does **not**
import ``domain.taxonomy``: a single sibling import would make ``cdk synth`` fail
with an ``ImportError`` naming neither this file nor the reason.

That split is why :func:`knn_index_body` takes an already-resolved ``space_type``
rather than a metric — the caller composes the two modules.
``infra/constants/_services/vectors.py`` loads both by path and does exactly that,
following the six existing loaders in ``infra/constants/_services/opensearch.py``.
The taxonomy strings appearing in :data:`SYSTEM_VECTOR_INDEXES` are therefore
plain literals here; a drift test cross-checks every one of them against the real
enums, which gives the same guarantee as an import that this module cannot have.

This is the single source the provisioner, the seeder, the write path and the
tests all read. A vector index registered from a bare or hand-written body gets a
dynamically inferred mapping, and for a KNN index the failure is worse than a
degraded query: an index whose
``embedding`` field is not ``knn_vector`` accepts every write and matches nothing.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "DEFAULT_HNSW",
    "DEFAULT_REFRESH_INTERVAL",
    "DEFAULT_REPLICAS",
    "OPENSEARCH_VECTOR_FIELD",
    "SYSTEM_VECTOR_INDEXES",
    "SYSTEM_VECTOR_ROUTES",
    "TOTAL_FIELDS_LIMIT",
    "concrete_index",
    "document_id",
    "index_meta",
    "index_placement",
    "index_record",
    "knn_index_body",
    "read_alias",
    "s3_index_name",
    "tenant_read_alias",
    "write_alias",
]

# ---------------------------------------------------------------------------
# Physical naming
#
# Names are GENERIC — driven by `backend` + `ordinal`, never by taxonomy or
# geometry. A compound name (`vec-video-visual-segment-shot-000001`) duplicates in
# a string what the route and index records already hold as fields, and every
# duplication is a place they can disagree.
#
# The backend segment is the one exception, and it earns it: geometry is
# per-revision and taxonomy is per-route, so both go stale in a string, but an
# index's backend is fixed for its entire life. A backend migration is not a
# rename — you mint a new index in the new store and repoint the route, so both
# names stay accurate throughout. It also means `_cat/indices` can only ever
# contain `vec-osm-*` and S3 Vectors `ListIndexes` only `vec-s3-*`, so a
# misrouted create is visible, and the OpenSearch FGAC pattern narrows from
# `vec-*` to `vec-osm-*`.
# ---------------------------------------------------------------------------

#: Name segment for an OpenSearch **Managed** domain.
#:
#: If OpenSearch Serverless is ever added the sibling should be ``aoss`` — the AWS
#: IAM service prefix — not ``oss``, which reads as "open source software".
_BACKEND_SEGMENT_OPENSEARCH = "osm"

#: Name segment for S3 Vectors.
_BACKEND_SEGMENT_S3 = "s3"

_PREFIX = "vec"


def concrete_index(ordinal: int, revision: int) -> str:
    """Concrete OpenSearch index name for an ordinal at a revision.

    The revision stays in the name because it is the one piece of physical state
    an operator must see in ``_cat/indices`` during a cutover: two revisions
    coexisting is the normal, correct state, and a name that hides it makes the
    cutover unobservable. It is ``r``-prefixed and zero-padded so lexical sort
    equals numeric sort, and so a concrete index can never be misread as another
    alias suffix.

    Args:
        ordinal: The index's stable, never-reused ordinal.
        revision: Revision number, 1-based.

    Returns:
        e.g. ``vec-osm-0001-r001``.

    Raises:
        ValueError: Either value is not positive.
    """
    _assert_positive(ordinal=ordinal, revision=revision)
    return f"{_PREFIX}-{_BACKEND_SEGMENT_OPENSEARCH}-{ordinal:04d}-r{revision:03d}"


def read_alias(ordinal: int) -> str:
    """Stable OpenSearch read alias for an ordinal — what queries target."""
    _assert_positive(ordinal=ordinal)
    return f"{_PREFIX}-{_BACKEND_SEGMENT_OPENSEARCH}-{ordinal:04d}-read"


def write_alias(ordinal: int) -> str:
    """Stable OpenSearch write alias for an ordinal — what indexers target."""
    _assert_positive(ordinal=ordinal)
    return f"{_PREFIX}-{_BACKEND_SEGMENT_OPENSEARCH}-{ordinal:04d}-write"


def tenant_read_alias(ordinal: int, tenant_id: str) -> str:
    """Per-tenant filtered read alias for an ordinal.

    **Built now, wired later.** Per-tenant isolation is deferred: the default
    tenant ships with unfiltered aliases. This exists so the deferral is a named
    gap with a helper waiting rather than an idea in a document, and because
    ``tenant_id`` is mandatory on every document from day one, the retrofit is an
    ``update_aliases`` call plus a route edit — no backfill, no caller changes.

    The eventual shape is asymmetric on purpose: reads go through a filtered alias
    (``{"filter": {"term": {"tenant_id": ...}}}``), writes through the shared
    unfiltered write alias with ``tenant_id`` in the document. A filtered alias
    applies its filter to searches reliably; relying on it to *inject* a field on
    writes is version-dependent and fragile.

    Args:
        ordinal: The index's ordinal.
        tenant_id: Tenant the alias is scoped to.

    Returns:
        e.g. ``vec-osm-0001-t-acme-read``.

    Raises:
        ValueError: ``ordinal`` is not positive, or ``tenant_id`` is empty.
    """
    _assert_positive(ordinal=ordinal)
    normalized = str(tenant_id or "").strip()
    if not normalized:
        raise ValueError("tenant_id is required to build a per-tenant read alias")
    return f"{_PREFIX}-{_BACKEND_SEGMENT_OPENSEARCH}-{ordinal:04d}-t-{normalized}-read"


def s3_index_name(ordinal: int) -> str:
    """S3 Vectors index name for an ordinal.

    No revision segment: S3 Vectors has no alias concept, so there is nothing to
    repoint and a revision in the name would be a rename with no cutover
    mechanism behind it. A geometry change there is a new ordinal.

    Args:
        ordinal: The index's ordinal.

    Returns:
        e.g. ``vec-s3-0002``.

    Raises:
        ValueError: ``ordinal`` is not positive.
    """
    _assert_positive(ordinal=ordinal)
    return f"{_PREFIX}-{_BACKEND_SEGMENT_S3}-{ordinal:04d}"


def _assert_positive(**values: int) -> None:
    """Reject non-positive name components before they reach a name."""
    for name, value in values.items():
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise ValueError(f"{name} must be a positive integer, got {value!r}")


# ---------------------------------------------------------------------------
# Deterministic document identity
# ---------------------------------------------------------------------------


def document_id(
    asset_id: str,
    *,
    representation: str,
    granularity: str,
    representation_id: str | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    model_id: str = "",
    model_version: str = "",
    bbox: dict[str, float] | None = None,
) -> str:
    """Deterministic document id for one embedding.

    Component order::

        {asset_id}
          #rep:{representation_id}
          #gran:{granularity}
          #seg:{start_ms}-{end_ms}
          #box:{x}-{y}-{w}-{h}
          #kind:{representation}
          #model:{model_id}@{model_version}

    Three properties this order buys, each load-bearing:

    * **``asset_id`` is the prefix** because S3 Vectors has no delete-by-filter —
      delete-by-asset is a key-prefix sweep, so any axis placed ahead of the asset
      would make deletion walk the whole index.
    * **``#kind:`` separates the families of one clip.** Marengo returns
      ``visual``, ``audio`` and ``transcription`` for the *same* time range; without
      this axis all three collapse onto one id and two are silently overwritten.
    * **Model and version are in the id** so an A/B against a new encoder coexists
      with the incumbent instead of overwriting it. ``is_latest_version`` is what
      keeps the query clean.

    Re-embedding the same content with the same model reproduces the same id, which
    is the entire idempotency mechanism for a pipeline re-run: both backends upsert
    by id, so a non-deterministic id turns every re-run into near-duplicate search
    hits that read as a relevance bug months later.

    A one-sided time range is dropped rather than half-written: inventing the
    missing bound would fabricate data, and an id that lies about its coverage is
    worse than one that omits it.

    Args:
        asset_id: The asset this embedding belongs to.
        representation: Canonical representation (``visual``, ``audio``, ...).
        granularity: Canonical granularity (``segment``, ``asset``, ...).
        representation_id: The rendition that was embedded, when known.
        start_ms: Clip start in integer milliseconds.
        end_ms: Clip end in integer milliseconds.
        model_id: Producing model identifier.
        model_version: Producing model version.
        bbox: Normalized ``{x, y, w, h}`` for ``region`` granularity.

    Returns:
        The document id.

    Raises:
        ValueError: ``asset_id``, ``representation`` or ``granularity`` is empty, or
            the time range is inverted.
    """
    if not asset_id:
        raise ValueError("asset_id is required to build a document id")
    if not representation:
        raise ValueError("representation is required to build a document id")
    if not granularity:
        raise ValueError("granularity is required to build a document id")

    parts = [asset_id]
    if representation_id:
        parts.append(f"#rep:{representation_id}")
    parts.append(f"#gran:{granularity}")

    if start_ms is not None and end_ms is not None:
        if end_ms < start_ms:
            raise ValueError(
                f"time range is inverted for asset {asset_id!r}: "
                f"start_ms={start_ms} > end_ms={end_ms}"
            )
        parts.append(f"#seg:{start_ms}-{end_ms}")

    if bbox:
        parts.append(
            "#box:"
            f"{bbox.get('x', 0.0):.4f}-{bbox.get('y', 0.0):.4f}-"
            f"{bbox.get('w', 0.0):.4f}-{bbox.get('h', 0.0):.4f}"
        )

    parts.append(f"#kind:{representation}")

    if model_id or model_version:
        parts.append(f"#model:{model_id}@{model_version}")

    return "".join(parts)


# ---------------------------------------------------------------------------
# OpenSearch mapping body
# ---------------------------------------------------------------------------

#: The KNN field name. One vector field per index, because index identity already
#: carries representation and geometry.
#:
#: A different name here does not error — OpenSearch dynamic mapping accepts the
#: document as a plain float array — it produces an index whose vectors are not
#: KNN-searchable at all, which surfaces months later as "semantic search returns
#: nothing".
OPENSEARCH_VECTOR_FIELD = "embedding"

#: HNSW parameters. ``ef_search`` is an index-level setting; ``m`` and
#: ``ef_construction`` are per-field method parameters.
DEFAULT_HNSW: dict[str, int] = {"m": 16, "ef_construction": 256, "ef_search": 512}

DEFAULT_REPLICAS = 1
DEFAULT_REFRESH_INTERVAL = "5s"

#: The embedding document schema is closed and fully declared, so a field cap well
#: above it is a tripwire for an accidental dynamic expansion rather than a limit
#: anything legitimate approaches.
TOTAL_FIELDS_LIMIT = 200


def index_meta(declaration: dict[str, Any]) -> dict[str, Any]:
    """The ``mappings._meta`` payload that makes a generically-named index self-describing.

    Generic names cost legibility: an operator in the OpenSearch console sees a
    dozen indistinguishable ``vec-osm-000N`` indexes. ``_meta`` buys it back
    *inside OpenSearch* — ``GET vec-osm-0001-r001/_mapping`` then answers "what is
    this?" completely, with no DynamoDB lookup, which matters most in exactly the
    situation where the registry is unreachable. OpenSearch ignores ``_meta``, so
    it is free at query time.

    **Descriptive, never authoritative.** DynamoDB remains the source of truth; a
    mismatch means the index predates a declaration change, which is what the
    provisioner's convergence check exists to notice.

    Args:
        declaration: One entry from :data:`SYSTEM_VECTOR_INDEXES`, or any dict
            carrying the same keys.

    Returns:
        The ``_meta`` object.
    """
    geometry = declaration.get("geometry") or {}
    return {
        "index_id": declaration.get("index_id", ""),
        "slug": declaration.get("slug", ""),
        "ordinal": declaration.get("ordinal"),
        "modality": declaration.get("modality", ""),
        "representation": declaration.get("representation", ""),
        "granularity": declaration.get("granularity", ""),
        "dimension": geometry.get("dimension"),
        "similarity_metric": geometry.get("similarity_metric", ""),
        "revision": declaration.get("revision"),
        "declared_by": "media-lake/indexes",
    }


def knn_index_body(
    declaration: dict[str, Any],
    *,
    space_type: str,
) -> dict[str, Any]:
    """Build the complete OpenSearch create-index body for a vector declaration.

    ``space_type`` is passed in already resolved rather than derived from the
    declaration's metric, because this module cannot import
    ``domain.taxonomy.space_type_for`` (see the module docstring). The caller
    composes the two.

    Everything this body sets is **creation-time-only** in OpenSearch:
    ``index.knn``, the ``knn_vector`` dimension, ``space_type``, engine and HNSW
    parameters. ``put_mapping`` convergence — the mechanism every other index in
    this repo heals with — physically cannot change any of them. That is the whole
    reason revisions and aliases exist: a geometry change mints a new revision and
    repoints, it never converges in place.

    ``dynamic: "strict"`` because the embedding schema is closed. An undeclared
    field is a bug, and failing the write is strictly better than minting a field
    nobody queries: the alternative is a mapping that grows silently until a
    ``term`` filter starts missing documents.

    Args:
        declaration: One entry from :data:`SYSTEM_VECTOR_INDEXES`.
        space_type: Resolved OpenSearch space type (e.g. ``cosinesimil``).

    Returns:
        A ``{"settings": ..., "mappings": ...}`` body.

    Raises:
        ValueError: The declaration has no positive ``geometry.dimension``, or
            ``space_type`` is empty.
    """
    geometry = declaration.get("geometry") or {}
    dimension = geometry.get("dimension")
    if not isinstance(dimension, int) or isinstance(dimension, bool) or dimension < 1:
        raise ValueError(
            f"declaration {declaration.get('slug', '<unnamed>')!r} has no positive "
            f"geometry.dimension (got {dimension!r})"
        )
    if not space_type:
        raise ValueError(
            f"declaration {declaration.get('slug', '<unnamed>')!r} needs a resolved "
            "space_type; pass domain.taxonomy.space_type_for(metric)"
        )

    parameters = {**DEFAULT_HNSW, **(geometry.get("parameters") or {})}
    ef_search = parameters.get("ef_search", DEFAULT_HNSW["ef_search"])

    return {
        "settings": {
            "index": {
                "knn": True,
                "knn.algo_param.ef_search": ef_search,
                "number_of_shards": declaration.get("shards", 1),
                "number_of_replicas": declaration.get("replicas", DEFAULT_REPLICAS),
                "refresh_interval": declaration.get("refresh_interval", DEFAULT_REFRESH_INTERVAL),
                "mapping.total_fields.limit": TOTAL_FIELDS_LIMIT,
            }
        },
        "mappings": {
            "_meta": index_meta(declaration),
            "dynamic": "strict",
            "properties": _document_properties(
                dimension=dimension,
                space_type=space_type,
                engine=geometry.get("engine", "faiss"),
                method=geometry.get("method", "hnsw"),
                m=parameters.get("m", DEFAULT_HNSW["m"]),
                ef_construction=parameters.get("ef_construction", DEFAULT_HNSW["ef_construction"]),
            ),
        },
    }


def _document_properties(
    *,
    dimension: int,
    space_type: str,
    engine: str,
    method: str,
    m: int,
    ef_construction: int,
) -> dict[str, Any]:
    """The embedding document's field mapping."""
    return {
        OPENSEARCH_VECTOR_FIELD: {
            "type": "knn_vector",
            "dimension": dimension,
            "method": {
                "name": method,
                "space_type": space_type,
                "engine": engine,
                "parameters": {"ef_construction": ef_construction, "m": m},
            },
        },
        # --- identity and lineage ---
        "tenant_id": {"type": "keyword"},
        "asset_id": {"type": "keyword"},
        "representation_id": {"type": "keyword"},
        "segment_id": {"type": "keyword"},
        "embedding_set_id": {"type": "keyword"},
        # Stored and returnable, never queried: indexing a long high-cardinality
        # URI costs shard space for nothing.
        "source_uri": {"type": "keyword", "index": False},
        "content_hash": {"type": "keyword"},
        # --- taxonomy, denormalized from the index onto every document ---
        #
        # Three of these are fixed by the index a document lives in, and are
        # carried anyway on purpose: a route can fan out across indexes, and a
        # fan-out hit is uninterpretable if the caller must know which index
        # produced it to know what the vector covers.
        "modality": {"type": "keyword"},
        "embedding_representation": {"type": "keyword"},
        "embedding_granularity": {"type": "keyword"},
        "segmentation_method": {"type": "keyword"},
        # `dynamic: false` rather than strict: this is a bag of segmenter knobs
        # whose keys legitimately vary by method, and strict would reject a new
        # segmenter's parameter set. Stored and returnable, not individually
        # queryable — the correct trade for provenance nobody filters on.
        "segmentation_params": {"type": "object", "dynamic": False, "enabled": True},
        # --- temporal: ms canonical, the rest derived ---
        "start_ms": {"type": "long"},
        "end_ms": {"type": "long"},
        "duration_ms": {"type": "long"},
        "start_seconds": {"type": "float"},
        "end_seconds": {"type": "float"},
        "start_timecode": {"type": "keyword"},
        "end_timecode": {"type": "keyword"},
        "frame_rate": {"type": "float"},
        "frame_number": {"type": "long"},
        # --- model provenance ---
        "model_id": {"type": "keyword"},
        "model_version": {"type": "keyword"},
        "model_provider": {"type": "keyword"},
        "inference_provider": {"type": "keyword"},
        # Asymmetric encoders need this: query and passage vectors are not
        # interchangeable.
        "model_input_type": {"type": "keyword"},
        # Redundant with the mapping and worth the byte: it is what makes "why is
        # recall bad" answerable with a terms aggregation instead of a guess.
        "embedding_dimension": {"type": "integer"},
        # --- lifecycle ---
        "status": {"type": "keyword"},
        # MUST be filtered in every KNN query, or a re-embed returns each segment
        # twice. KNN returns a fixed top-K, so filtering after retrieval shrinks
        # the page instead of deepening it.
        "is_latest_version": {"type": "boolean"},
        "superseded_by": {"type": "keyword"},
        "embedded_at": {"type": "date"},
        # Differs from `embedded_at` on a backfill, and the gap is the only way to
        # spot a stalled indexer.
        "indexed_at": {"type": "date"},
        "confidence": {"type": "float"},
        "bbox": {
            "properties": {
                "x": {"type": "float"},
                "y": {"type": "float"},
                "w": {"type": "float"},
                "h": {"type": "float"},
            }
        },
        # --- pipeline provenance ---
        #
        # Makes "delete everything that bad pipeline run produced" a
        # delete_by_query instead of an incident.
        "pipeline_id": {"type": "keyword"},
        "execution_id": {"type": "keyword"},
        "node_id": {"type": "keyword"},
        "node_run_id": {"type": "keyword"},
    }


# ---------------------------------------------------------------------------
# System declarations
#
# Ordinals are GLOBAL and never reused, including after retirement — reusing one
# would point a stale alias or a cached target at unrelated vectors. System
# ordinals are declared here; admin-created indexes draw from a DynamoDB atomic
# counter initialised past them.
#
# Taxonomy values are plain literals because this module cannot import the enums
# (module docstring). `test_vector_mappings.py` cross-checks every one against
# `domain.taxonomy`, which is the same guarantee an import would give.
# ---------------------------------------------------------------------------

_DEFAULT_TENANT = "default"

#: 512 is TwelveLabs Marengo Embed 3.0's fixed output width (reduced from 2.7's
#: 1024). It exposes no dimension parameter, so this is not a preference.
_MARENGO_3_DIMENSION = 512

#: DINOv2 ViT-S/14 shot centroids. The one width that is not 512.
_DINOV2_DIMENSION = 384

#: WeSpeaker ResNet34-LM voiceprints. Fixed by the model, not a preference —
#: corroborated by the pinned ONNX graph's output signature (`[B, 256]`) and by
#: m2cv6's pyannote `pipeline_config.json` (`embedding_dim: 256`).
_WESPEAKER_DIMENSION = 256

_COSINE_GEOMETRY: dict[str, Any] = {
    "dimension": _MARENGO_3_DIMENSION,
    "similarity_metric": "cosine",
    "engine": "faiss",
    "method": "hnsw",
    "parameters": dict(DEFAULT_HNSW),
}


SYSTEM_VECTOR_INDEXES: tuple[dict[str, Any], ...] = (
    {
        "index_id": "vidx-video-visual-segment",
        "ordinal": 1,
        "slug": "video-visual-segment",
        "embedding_space": "marengo-3.0",
        "name": "Video · Visual · Segment",
        "description": "Marengo 3.0 visual clip embeddings for video — 'find this moment'.",
        "tenant_id": _DEFAULT_TENANT,
        "modality": "video",
        "representation": "visual",
        "granularity": "segment",
        "geometry": dict(_COSINE_GEOMETRY),
        "backend": "opensearch",
        "revision": 1,
        # A segment corpus is 100-1000x an asset corpus for the same library, so
        # it is the only declaration that starts with more than one shard.
        "shards": 2,
        "expected_models": [
            {
                "model_id": "twelvelabs.marengo-embed-3-0-v1:0",
                "model_version": "3.0",
                "provider_id": "bedrock",
            }
        ],
    },
    {
        "index_id": "vidx-video-visual-segment-shot",
        "ordinal": 2,
        # The `-shot` discriminator carries SEMANTIC distinction, never geometry:
        # a 384 -> 512 migration here must not rename the index.
        "slug": "video-visual-segment-shot",
        "embedding_space": "dinov2-vits14-reg",
        "name": "Video · Visual · Shot centroid",
        "description": "DINOv2 ViT-S/14 shot centroids for video.",
        "tenant_id": _DEFAULT_TENANT,
        "modality": "video",
        "representation": "visual",
        "granularity": "segment",
        "geometry": {**_COSINE_GEOMETRY, "dimension": _DINOV2_DIMENSION},
        # Stays on S3 Vectors, unchanged from today. It is also the one target
        # with no alias concept at all, which is precisely the case an
        # OpenSearch-alias-only routing indirection could not cover — the
        # justification for the L1 route layer, present on day one rather than
        # hypothetical.
        "backend": "s3_vector",
        "revision": 1,
        "expected_models": [{"model_id": "dinov2-vits14-reg-cls", "model_version": "1.0"}],
    },
    {
        "index_id": "vidx-image-visual-asset",
        "ordinal": 3,
        "slug": "image-visual-asset",
        "embedding_space": "marengo-3.0",
        "name": "Image · Visual · Asset",
        "description": "Marengo 3.0 whole-image embeddings — 'find similar images'.",
        "tenant_id": _DEFAULT_TENANT,
        "modality": "image",
        "representation": "visual",
        "granularity": "asset",
        "geometry": dict(_COSINE_GEOMETRY),
        "backend": "opensearch",
        "revision": 1,
        "shards": 1,
        "expected_models": [
            {
                "model_id": "twelvelabs.marengo-embed-3-0-v1:0",
                "model_version": "3.0",
                "provider_id": "bedrock",
            }
        ],
    },
    {
        "index_id": "vidx-text-asset",
        "ordinal": 4,
        # `(text, text, asset)` collapses the duplicate leading segment, which is
        # why slugs are declared rather than purely derived — derivation yields
        # `text-text-asset`.
        "slug": "text-asset",
        "name": "Text · Asset",
        "description": "Embeddings of assets that ARE text — scripts, caption files, documents.",
        "tenant_id": _DEFAULT_TENANT,
        "modality": "text",
        "representation": "text",
        "granularity": "asset",
        "geometry": dict(_COSINE_GEOMETRY),
        "backend": "opensearch",
        "revision": 1,
        "shards": 1,
        "expected_models": [],
    },
    # ── Ordinals 5 and 6: the other two families of ONE Marengo 3.0 call ──────
    #
    # Declared with the write path rather than earlier, because the write path is what writes
    # them. That is this repo's own rule, recorded in `search_platform.py` after
    # `search-0001` / `collections-0001` / `connectors-0001` were provisioned and
    # queried by nothing: "re-add one when it has a consumer."
    #
    # Together with ordinal 1 these are the three indexes a single
    # `twelvelabs.marengo-embed-3-0-v1:0` invocation fills — the model returns
    # visual, audio and transcription by default, so three separate calls would be
    # three bills for embeddings it produces together.
    #
    # WHY THREE INDEXES AND NOT ONE. Marengo is a joint 512-d cosine space (a text
    # query retrieves visual content), so one index would give exact cross-modal
    # ranking in a single query. Three were chosen because "search only the
    # transcript" is then free with no filter, HNSW graph quality is better on a
    # homogeneous corpus, and the three grow at very different rates. The usual
    # cost of splitting — losing exact cross-modal ranking — does NOT apply here:
    # in a shared cosine space the scores are directly comparable across indexes,
    # so a `fan_out_max` route over the three is exactly equivalent to a
    # single-index query rather than an approximation. (This is the one case where
    # RRF would be strictly worse: it discards the comparable scores it exists to
    # work around.) The composite route lands with the query path.
    {
        "index_id": "vidx-video-audio-segment",
        "ordinal": 5,
        "slug": "video-audio-segment",
        "embedding_space": "marengo-3.0",
        "name": "Video · Audio · Segment",
        "description": (
            "Marengo 3.0 audio-track clip embeddings for video — 'find this sound', "
            "music beds, ambience, speaker timbre."
        ),
        "tenant_id": _DEFAULT_TENANT,
        "modality": "video",
        "representation": "audio",
        "granularity": "segment",
        "geometry": dict(_COSINE_GEOMETRY),
        "backend": "opensearch",
        "revision": 1,
        # Two shards for the same reason ordinal 1 has them: a segment corpus is
        # 100-1000x an asset corpus for the same library.
        "shards": 2,
        "expected_models": [
            {
                "model_id": "twelvelabs.marengo-embed-3-0-v1:0",
                "model_version": "3.0",
                "provider_id": "bedrock",
            }
        ],
    },
    {
        "index_id": "vidx-video-text-segment",
        "ordinal": 6,
        # `(video, text, segment)` — NOT the same corpus as ordinal 4's
        # `text-asset`. This is the taxonomy earning its keep: a video's
        # transcript is modality `video`, representation `text`, whereas
        # `text-asset` is for assets that ARE text (scripts, caption files).
        # Two corpora answering two different questions, separated by the 3-part
        # selector without either having to be non-default.
        "slug": "video-text-segment",
        "embedding_space": "marengo-3.0",
        "name": "Video · Transcript · Segment",
        "description": (
            "Marengo 3.0 transcription clip embeddings for video — 'find where this "
            "was said', in the same joint space as the visual vectors."
        ),
        "tenant_id": _DEFAULT_TENANT,
        "modality": "video",
        "representation": "text",
        "granularity": "segment",
        "geometry": dict(_COSINE_GEOMETRY),
        "backend": "opensearch",
        "revision": 1,
        "shards": 2,
        "expected_models": [
            {
                "model_id": "twelvelabs.marengo-embed-3-0-v1:0",
                "model_version": "3.0",
                "provider_id": "bedrock",
            }
        ],
    },
    # ── Ordinal 7: the FUSED family ───────────────────────────────────────────
    #
    # Marengo's `embeddingType: fused_embedding` returns a fourth vector per clip: a
    # weighted cross-modal fusion of every requested family, tagged
    # `embeddingOption: "fused"` and mapped to representation `multimodal`.
    #
    # DECLARED EVEN THOUGH NOTHING WRITES TO IT BY DEFAULT, and that is a deliberate
    # departure from this file's own "re-add one when it has a consumer" rule. The
    # rule exists because `search-0001` / `collections-0001` / `connectors-0001` were
    # provisioned and queried by nothing — but those had no possible consumer. This
    # one is a single config flag away: `generate-embeddings` has a `fusedEmbedding`
    # checkbox, the Models Service emits `embeddingType`, the normalizer accepts the
    # `fused` option, and `store-embeddings` maps it to `multimodal`. Without this
    # declaration that whole path ends in a refusal at the store step — so the
    # alternative to an empty index is a documented trap.
    #
    # It stays empty until somebody ticks the box, which costs one OpenSearch index
    # holding no documents. That is the price of "supported" meaning it works.
    {
        "index_id": "vidx-video-multimodal-segment",
        "ordinal": 7,
        "slug": "video-multimodal-segment",
        "embedding_space": "marengo-3.0",
        "name": "Video · Multimodal · Segment",
        "description": (
            "Marengo 3.0 FUSED clip embeddings for video — one cross-modal vector per "
            "clip combining visual, audio and transcript. Empty unless a pipeline "
            "enables fused embeddings."
        ),
        "tenant_id": _DEFAULT_TENANT,
        "modality": "video",
        "representation": "multimodal",
        "granularity": "segment",
        "geometry": dict(_COSINE_GEOMETRY),
        "backend": "opensearch",
        "revision": 1,
        "shards": 2,
        "expected_models": [
            {
                "model_id": "twelvelabs.marengo-embed-3-0-v1:0",
                "model_version": "3.0",
                "provider_id": "bedrock",
            }
        ],
    },
    # ── Ordinals 8 and 9: an AUDIO ASSET's own families ───────────────────────
    #
    # Modality `audio`, not `video`. An audio asset (a podcast, a music stem, an
    # interview recording) is a different corpus from a video's audio TRACK — ordinal
    # 5 is `(video, audio, segment)`, reached by embedding a video. Both exist because
    # the questions differ: "find this sound in our video library" and "find this
    # sound in our audio library" are not the same search, and the leading selector
    # component separates them without either being non-default.
    #
    # BOTH families are declared because Marengo's audio default is
    # `['audio', 'transcription']`. Declaring only the audio one would force the
    # provider request builder to keep narrowing audio input to `['audio']` — which is
    # the SAME suppression bug that hid the transcript family for video, and fixing it
    # for one modality while leaving it for the other would be arbitrary.
    {
        "index_id": "vidx-audio-segment",
        "ordinal": 8,
        # `(audio, audio, segment)` collapses its duplicate leading segment, the same
        # rule that turns `(text, text, asset)` into `text-asset`. Deriving it would
        # give `audio-audio-segment`, which `slug_is_valid` rejects — which is exactly
        # why slugs are declared and then checked against the derivation.
        "slug": "audio-segment",
        "embedding_space": "marengo-3.0",
        "name": "Audio · Audio · Segment",
        "description": (
            "Marengo 3.0 audio clip embeddings for audio assets — 'find this sound', "
            "music, ambience, speaker timbre."
        ),
        "tenant_id": _DEFAULT_TENANT,
        "modality": "audio",
        "representation": "audio",
        "granularity": "segment",
        "geometry": dict(_COSINE_GEOMETRY),
        "backend": "opensearch",
        "revision": 1,
        "shards": 2,
        "expected_models": [
            {
                "model_id": "twelvelabs.marengo-embed-3-0-v1:0",
                "model_version": "3.0",
                "provider_id": "bedrock",
            }
        ],
    },
    {
        "index_id": "vidx-audio-text-segment",
        "ordinal": 9,
        "slug": "audio-text-segment",
        "embedding_space": "marengo-3.0",
        "name": "Audio · Transcript · Segment",
        "description": (
            "Marengo 3.0 transcription clip embeddings for audio assets — 'find where "
            "this was said', in the same joint space as the audio vectors."
        ),
        "tenant_id": _DEFAULT_TENANT,
        "modality": "audio",
        "representation": "text",
        "granularity": "segment",
        "geometry": dict(_COSINE_GEOMETRY),
        "backend": "opensearch",
        "revision": 1,
        "shards": 2,
        "expected_models": [
            {
                "model_id": "twelvelabs.marengo-embed-3-0-v1:0",
                "model_version": "3.0",
                "provider_id": "bedrock",
            }
        ],
    },
    {
        "index_id": "vidx-audio-speaker-segment",
        "ordinal": 10,
        "slug": "audio-speaker-segment",
        "embedding_space": "wespeaker-resnet34-lm",
        "name": "Audio · Speaker · Turn",
        "description": (
            "pyannote/WeSpeaker voiceprints, one per diarized speaker turn — 'who is "
            "speaking', and 'where else has this voice been heard'."
        ),
        "tenant_id": _DEFAULT_TENANT,
        "modality": "audio",
        # The one declaration that is not a Marengo/DINOv2 CONTENT space. A speaker
        # encoder keeps timbre and discards content, which is the inverse of `text`
        # and orthogonal to `audio` — see `Representation.SPEAKER`. Matching a
        # voiceprint against any neighbouring space returns confident nonsense.
        "representation": "speaker",
        "granularity": "segment",
        # 256, not 512: WeSpeaker ResNet34-LM's fixed output width. Independently
        # corroborated twice — m2cv6's pyannote `pipeline_config.json` declares
        # `embedding_dim: 256`, and the pinned ONNX graph's output is `[B, 256]`.
        "geometry": {**_COSINE_GEOMETRY, "dimension": _WESPEAKER_DIMENSION},
        # S3 Vectors, matching the platform decision for voice identity. Note this
        # makes it the SECOND s3_vector target and so the second with no alias
        # concept: per-tenant reads are a query-side metadata filter on `tenant_id`,
        # not a filtered alias. `tenant_id` is mandatory on every document from day
        # one, so wiring that filter later needs no backfill.
        "backend": "s3_vector",
        "revision": 1,
        "expected_models": [
            {"model_id": "wespeaker-voxceleb-resnet34-lm-onnx", "model_version": "1.0.0"}
        ],
    },
    # ── Ordinals 11 and 12: TwelveLabs Marengo 3.5 (SaaS) ─────────────────────
    #
    # Same taxonomy AND same width as ordinals 1 and 5 — video / visual|audio /
    # segment / 512 — and yet a DIFFERENT vector space: TwelveLabs states Marengo 3.5
    # embeddings "are not compatible with Marengo 3.0 embeddings". A 3.5 query
    # against a 3.0 index returns plausible, wrong neighbours with nothing in the
    # scores to reveal it. So these are separate indexes, and `embedding_space` is
    # what makes their routes uniquely addressable: the 5-part selector
    # (modality, representation, granularity, dimension, space) has one answer each.
    #
    # NON-DEFAULT on their 3-part selector (see `_NON_DEFAULT_ORDINALS`), exactly as
    # the 384-d shot index is: an underspecified resolve keeps landing on the 3.0
    # indexes every existing pipeline and search profile already uses, and a caller
    # that wants 3.5 says so — by alias, or by `embeddingSpace=marengo-3.5`.
    #
    # Two families, not three: Marengo 3.5 has no separate `transcription` family.
    # Its unified audio encoder folds speech into `audio`, so a spoken-word query
    # lands on ordinal 12. Fused vectors need time-based metadata on 3.5, which
    # nothing sends yet, so their index waits for a producer ("has a consumer").
    {
        "index_id": "vidx-video-visual-segment-m35",
        "ordinal": 11,
        "slug": "video-visual-segment-m35",
        "embedding_space": "marengo-3.5",
        "name": "Video · Visual · Segment (Marengo 3.5)",
        "description": (
            "TwelveLabs Marengo 3.5 visual clip embeddings for video — 'find this moment' "
            "in the Marengo 3.5 space."
        ),
        "tenant_id": _DEFAULT_TENANT,
        "modality": "video",
        "representation": "visual",
        "granularity": "segment",
        "geometry": dict(_COSINE_GEOMETRY),
        "backend": "opensearch",
        "revision": 1,
        "shards": 2,
        "expected_models": [
            {"model_id": "marengo3.5", "model_version": "3.5", "provider_id": "twelvelabs"}
        ],
    },
    {
        "index_id": "vidx-video-audio-segment-m35",
        "ordinal": 12,
        "slug": "video-audio-segment-m35",
        "embedding_space": "marengo-3.5",
        "name": "Video · Audio · Segment (Marengo 3.5)",
        "description": (
            "TwelveLabs Marengo 3.5 audio clip embeddings for video — speech, music and "
            "non-dialog sound in one unified space."
        ),
        "tenant_id": _DEFAULT_TENANT,
        "modality": "video",
        "representation": "audio",
        "granularity": "segment",
        "geometry": dict(_COSINE_GEOMETRY),
        "backend": "opensearch",
        "revision": 1,
        "shards": 2,
        "expected_models": [
            {"model_id": "marengo3.5", "model_version": "3.5", "provider_id": "twelvelabs"}
        ],
    },
    # DELIBERATELY NOT DECLARED YET, for the "has a consumer" reason above: the
    # `*-asset` granularity siblings that `embeddingScope: ["clip","asset"]` would
    # fill. Unlike fused, nothing can request them without also choosing where they
    # go, so they are one declaration each when something does.
)


def _route(declaration: dict[str, Any], *, is_default: bool = True) -> dict[str, Any]:
    """Build the single-target route that fronts one declaration.

    Every system index gets exactly one route at seed time, with
    ``query_strategy: single``. Multi-target routes (rebuild fan-out, cross-index
    query views) are an operational edit to ``targets``, not something to
    pre-declare — a ``fan_out_*`` route has no executor until the query path
    lands, and this repo has been bitten specifically by provisioning
    alias-fronted indexes nothing queries.

    ``write_index_id`` is EXPLICIT rather than derived from ``role``. Deriving
    "the target whose role permits writes" is correct exactly until two targets
    do, at which point writes split silently across two graphs and neither is
    complete.
    """
    ordinal = declaration["ordinal"]
    backend = declaration["backend"]

    if backend == "opensearch":
        target = {
            "index_id": declaration["index_id"],
            "target_kind": "opensearch_alias",
            "read_target": read_alias(ordinal),
            "write_target": write_alias(ordinal),
            "role": "read_write",
            "weight": 1.0,
        }
    else:
        name = s3_index_name(ordinal)
        target = {
            "index_id": declaration["index_id"],
            "target_kind": "s3_vector_index",
            "read_target": name,
            "write_target": name,
            "role": "read_write",
            "weight": 1.0,
        }

    return {
        "route_id": f"vroute-{declaration['slug']}",
        "tenant_id": declaration["tenant_id"],
        "alias": declaration["slug"],
        "name": declaration["name"],
        "modality": declaration["modality"],
        "representation": declaration["representation"],
        "granularity": declaration["granularity"],
        "dimension": declaration["geometry"]["dimension"],
        "embedding_space": declaration.get("embedding_space"),
        "is_default": is_default,
        "targets": [target],
        "write_index_id": declaration["index_id"],
        "query_strategy": "single",
        "status": "active",
    }


#: Ordinal 2 is NOT default on its 3-tuple.
#:
#: It shares ``(video, visual, segment)`` with ordinal 1 and differs only by
#: dimension. Two defaults on one 3-tuple would make an underspecified resolve
#: ambiguous; leaving this one non-default keeps the 512-d clip index winning a
#: 3-part query unconditionally, while the 4-part selector including ``dimension``
#: still addresses this index uniquely.
#:
#: Ordinals 11 and 12 (Marengo 3.5) are non-default for the same reason, one axis
#: over: they share the 4-part selector with ordinals 1 and 5 and differ only by
#: ``embedding_space``, which addresses them uniquely.
_NON_DEFAULT_ORDINALS = frozenset({2, 11, 12})

SYSTEM_VECTOR_ROUTES: tuple[dict[str, Any], ...] = tuple(
    _route(declaration, is_default=declaration["ordinal"] not in _NON_DEFAULT_ORDINALS)
    for declaration in SYSTEM_VECTOR_INDEXES
)


def index_placement(declaration: dict[str, Any], *, bucket_name: str = "") -> dict[str, Any]:
    """Derive a declaration's physical placement from its ordinal and backend.

    Placement is derived rather than declared because it is entirely a function of
    ``(backend, ordinal, revision)`` — writing it out per declaration would be four
    more strings to keep in agreement with the naming helpers, and the seeder needs
    it computed anyway.

    The *record* that reaches DynamoDB stores the result (see
    ``domain.vector_index.OpenSearchPlacement``), so a later naming refactor cannot
    retroactively rewrite the addresses callers were already handed.

    Args:
        declaration: One entry from :data:`SYSTEM_VECTOR_INDEXES`.
        bucket_name: S3 Vectors bucket; only used for an ``s3_vector`` backend, and
            resolved from SSM at deploy time rather than declared here.

    Returns:
        ``{"opensearch": {...}}`` or ``{"s3_vector": {...}}``, ready to merge into a
        record.

    Raises:
        ValueError: The declaration names an unknown backend.
    """
    ordinal = declaration["ordinal"]
    backend = declaration["backend"]

    if backend == "opensearch":
        return {
            "opensearch": {
                "concrete_index": concrete_index(ordinal, declaration.get("revision", 1)),
                "read_alias": read_alias(ordinal),
                "write_alias": write_alias(ordinal),
                "shards": declaration.get("shards", 1),
                "replicas": declaration.get("replicas", DEFAULT_REPLICAS),
                "refresh_interval": declaration.get("refresh_interval", DEFAULT_REFRESH_INTERVAL),
            }
        }
    if backend == "s3_vector":
        return {
            "s3_vector": {
                "index_name": s3_index_name(ordinal),
                "bucket_name": bucket_name,
            }
        }
    raise ValueError(
        f"declaration {declaration.get('slug', '<unnamed>')!r} names unknown backend "
        f"{backend!r}; expected 'opensearch' or 's3_vector'"
    )


def index_record(declaration: dict[str, Any], *, bucket_name: str = "") -> dict[str, Any]:
    """A declaration expanded into a full, hydratable registry record.

    This is what the seeder writes and what ``domain.vector_index.VectorIndex``
    validates. Kept here rather than in the seeder so the declarations can be tested
    against the domain model directly — a declaration that cannot become a valid
    record is a deploy-time failure otherwise, discovered by CloudFormation rather
    than by a test.

    ``status`` is ``declared`` and NOT ``active``: the physical index does not exist
    until the provisioner creates it, and a record that claims ``active`` first is
    exactly the ``default-sys-vector-text`` defect — a resolvable row pointing at
    nothing.

    Args:
        declaration: One entry from :data:`SYSTEM_VECTOR_INDEXES`.
        bucket_name: S3 Vectors bucket, for an ``s3_vector`` backend.

    Returns:
        A record dict with placement filled in.
    """
    record = {key: value for key, value in declaration.items() if key not in {"shards", "replicas"}}
    record.update(index_placement(declaration, bucket_name=bucket_name))
    record.setdefault("status", "declared")
    record.setdefault("is_system", True)
    record.setdefault("provisioning_mode", "system")
    return record
