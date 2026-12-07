"""Vector taxonomy — the closed vocabularies the whole vector plane turns on.

**Stdlib only, and deliberately free of sibling imports** so CDK can execute this module at
synth time via ``spec_from_file_location`` without the Lambda runtime deps. A
single ``from domain.x import y`` here would make ``cdk synth`` fail with an
``ImportError`` that names neither this file nor the reason.

Four vocabularies plus two producer-boundary mappings. Every lookup in this module
is **total and never defaulted**: an unrecognised value raises. That is the whole
point of the file. A defaulted lookup routes an unknown embedding family into
whichever index happened to match and produces neighbours nobody can explain —
which is a relevance bug with no error anywhere, discovered months later, and
indistinguishable from a bad model.
"""

from __future__ import annotations

from enum import StrEnum

__all__ = [
    "GRANULARITY_BY_MARENGO_SCOPE",
    "REPRESENTATION_BY_MARENGO_OPTION",
    "S3_DISTANCE_BY_METRIC",
    "SPACE_TYPE_BY_METRIC",
    "Granularity",
    "Modality",
    "Representation",
    "SegmentationMethod",
    "SimilarityMetric",
    "TaxonomyError",
    "granularity_for_marengo_scope",
    "representation_for_marengo_option",
    "s3_distance_for",
    "slug_for",
    "slug_is_valid",
    "space_type_for",
]


class TaxonomyError(ValueError):
    """Raised when a value is outside a closed vocabulary.

    A distinct type because these are never recoverable by retry and never
    something to paper over with a default — the caller has produced or received
    a value the model has no place for, and the only correct response is to stop.
    """


class Modality(StrEnum):
    """What the source media *is*.

    Not what was embedded — that is :class:`Representation`. One video yields
    visual, audio and transcript embeddings; all three have ``modality: video``.
    """

    VIDEO = "video"
    IMAGE = "image"
    AUDIO = "audio"
    TEXT = "text"
    #: A joint embedding whose source spans kinds and cannot be attributed to one.
    MULTIMODAL = "multimodal"


class Representation(StrEnum):
    """Which aspect of the source was embedded — "the type of vector".

    Separate from :class:`Modality` because a single video yields several
    unrelated vector spaces, and a query vector from one must never be matched
    against another. This is the axis that decides which index a vector belongs
    in.
    """

    #: Pixels — frames, thumbnails, shot centroids.
    VISUAL = "visual"
    #: Waveform character — music, ambience, sound events.
    AUDIO = "audio"
    #: Spoken-word content. Distinct from ``audio`` because a speech encoder
    #: discards timbre that an audio encoder keeps, so the two spaces are not
    #: comparable even at the same width.
    SPEECH = "speech"
    #: WHO is speaking — a voiceprint. Distinct from BOTH neighbours above, and
    #: for the same reason the axis exists: a speaker encoder keeps timbre and
    #: discards content, ``speech`` keeps content and discards timbre, and
    #: ``audio`` characterises the waveform without attributing it to a person.
    #: Matching a voiceprint against any of them retrieves confident nonsense —
    #: nearest neighbours in the wrong space are still nearest neighbours.
    #:
    #: This is the space diarization clustering and cross-asset speaker identity
    #: run in (pyannote-family embeddings; 256-d at the time of writing). Pairs
    #: with ``Granularity.SEGMENT`` + ``SegmentationMethod.SPEAKER_TURN``.
    SPEAKER = "speaker"
    #: Language content — transcript text, captions, metadata, description.
    TEXT = "text"
    #: A joint space where a text query retrieves visual content (Marengo,
    #: CLIP-family, and Marengo's own ``fused`` output).
    MULTIMODAL = "multimodal"


class Granularity(StrEnum):
    """What the vector covers.

    Part of **index identity**, not merely a document field: asset-level and
    segment-level corpora differ by two to three orders of magnitude in document
    count, and one HNSW graph cannot have correct shard sizing, ``ef_search`` and
    force-merge policy for both.

    There is deliberately **no** ``shot`` value. A shot is a time range, so a
    shot-level vector is ``SEGMENT`` with ``SegmentationMethod.SHOT``. Adding
    ``shot`` here to make a shot-centroid index uniquely resolvable would be a
    taxonomy fudge in service of a routing problem, and the routing problem is
    solved properly by putting ``dimension`` in the route selector.
    """

    #: One vector for the whole asset. ``start_ms = 0``; ``end_ms`` is the asset
    #: duration when known and omitted otherwise.
    ASSET = "asset"
    #: A time range. Both bounds required, ``end_ms > start_ms``.
    SEGMENT = "segment"
    #: A single instant. Both bounds required and equal.
    FRAME = "frame"
    #: A spatial crop, optionally at an instant. Requires ``bbox``.
    REGION = "region"


class SegmentationMethod(StrEnum):
    """How the segment boundaries were *chosen*.

    A field, not index identity: two segmentations of the same asset in the same
    vector space are directly comparable and belong in one graph, so you filter
    rather than partition.

    **Derived from the request, never guessed from the output.** Marengo takes a
    ``segmentation`` object — ``{"method": "dynamic", ...}`` or
    ``{"method": "fixed", "fixed": {"durationSec": 6}}`` — so the producer knows
    exactly which strategy ran: ``dynamic`` → :attr:`SHOT` (AWS documents it as
    shot-boundary detection), ``fixed`` → :attr:`FIXED_INTERVAL` with
    ``interval_ms = durationSec * 1000``. A value inferred from output timings
    would be a guess; a value read off the request is a fact.
    """

    #: ``Granularity.ASSET`` — nothing was segmented.
    NONE = "none"
    #: Equal-duration windows. Carries ``interval_ms`` in ``segmentation_params``.
    FIXED_INTERVAL = "fixed_interval"
    #: Cut / shot-boundary detection.
    SHOT = "shot"
    #: Semantic scene grouping — coarser than a shot.
    SCENE = "scene"
    #: Silence-delimited audio.
    SILENCE = "silence"
    #: Diarization boundaries.
    SPEAKER_TURN = "speaker_turn"
    SENTENCE = "sentence"
    PARAGRAPH = "paragraph"
    #: I-frame or thumbnail extraction.
    KEYFRAME = "keyframe"
    MANUAL = "manual"


class SimilarityMetric(StrEnum):
    """Distance metric, in API and registry vocabulary.

    The storage spellings (``cosinesimil``, ``innerproduct``) never appear here,
    in an API contract, in a document, or in a registry record — only
    :data:`SPACE_TYPE_BY_METRIC` and :data:`S3_DISTANCE_BY_METRIC` produce them.
    """

    COSINE = "cosine"
    L2 = "l2"
    INNER_PRODUCT = "inner_product"


#: Registry metric → OpenSearch ``knn_vector.method.space_type``.
#:
#: ``cosinesimil`` on the Faiss engine requires **OpenSearch 2.19 or later**; the
#: platform domain is 3.3, so this is safe. Faiss normalizes vectors to unit
#: length for ``cosinesimil`` (it uses inner product internally), which means
#: **stored vectors differ from input vectors** — anything reading a vector back
#: out gets the normalized form.
SPACE_TYPE_BY_METRIC: dict[SimilarityMetric, str] = {
    SimilarityMetric.COSINE: "cosinesimil",
    SimilarityMetric.L2: "l2",
    SimilarityMetric.INNER_PRODUCT: "innerproduct",
}

#: Registry metric → S3 Vectors ``distanceMetric``.
#:
#: S3 Vectors supports only ``cosine`` and ``euclidean``. ``inner_product`` is
#: absent on purpose rather than mapped to a near-neighbour: silently storing an
#: inner-product corpus under a euclidean metric returns plausible, wrongly
#: ordered results.
S3_DISTANCE_BY_METRIC: dict[SimilarityMetric, str] = {
    SimilarityMetric.COSINE: "cosine",
    SimilarityMetric.L2: "euclidean",
}


#: Marengo ``embeddingOption`` → :class:`Representation`.
#:
#: TwelveLabs Marengo returns several embedding families per clip, each tagged
#: with an ``embeddingOption``, all sharing one time range. ``fused`` appears only
#: when the request asks for ``embeddingType: ["fused_embedding"]``.
REPRESENTATION_BY_MARENGO_OPTION: dict[str, Representation] = {
    "visual": Representation.VISUAL,
    "audio": Representation.AUDIO,
    "transcription": Representation.TEXT,
    "fused": Representation.MULTIMODAL,
}

#: Marengo ``embeddingScope`` → :class:`Granularity`.
#:
#: Granularity comes from this echoed field, **not** from whether time bounds are
#: present. Marengo accepts ``embeddingScope: ["clip", "asset"]`` and returns both
#: in one invocation. Inferring ``asset`` from "no time range" would misclassify a
#: clip vector whose timing failed to parse as a whole-asset embedding — quietly,
#: and in the one index where nobody would look for it.
GRANULARITY_BY_MARENGO_SCOPE: dict[str, Granularity] = {
    "clip": Granularity.SEGMENT,
    "asset": Granularity.ASSET,
}


def space_type_for(metric: SimilarityMetric | str) -> str:
    """Translate a registry metric to an OpenSearch ``space_type``.

    Raises rather than falling back. A defaulted lookup such as
    ``.get(metric, "l2")`` builds an L2 index when asked for something it does
    not recognise — an index that works, ranks wrongly, and reports no error at
    any point.

    Args:
        metric: Registry/API metric value.

    Returns:
        The OpenSearch ``space_type``.

    Raises:
        TaxonomyError: The metric is not a known :class:`SimilarityMetric`.
    """
    try:
        resolved = SimilarityMetric(metric)
    except ValueError as exc:
        raise TaxonomyError(
            f"unknown similarity metric {metric!r}; expected one of "
            f"{sorted(m.value for m in SimilarityMetric)}"
        ) from exc
    return SPACE_TYPE_BY_METRIC[resolved]


def s3_distance_for(metric: SimilarityMetric | str) -> str:
    """Translate a registry metric to an S3 Vectors ``distanceMetric``.

    Args:
        metric: Registry/API metric value.

    Returns:
        The S3 Vectors ``distanceMetric``.

    Raises:
        TaxonomyError: The metric is unknown, or is known but unsupported by S3
            Vectors (``inner_product``).
    """
    try:
        resolved = SimilarityMetric(metric)
    except ValueError as exc:
        raise TaxonomyError(
            f"unknown similarity metric {metric!r}; expected one of "
            f"{sorted(m.value for m in SimilarityMetric)}"
        ) from exc

    distance = S3_DISTANCE_BY_METRIC.get(resolved)
    if distance is None:
        raise TaxonomyError(
            f"S3 Vectors does not support the {resolved.value!r} metric "
            f"(it offers {sorted(S3_DISTANCE_BY_METRIC.values())}). Declare this index on "
            "the opensearch backend, or choose a supported metric — mapping it to a "
            "near-neighbour metric would return plausible, wrongly ordered results."
        )
    return distance


def representation_for_marengo_option(option: str | None) -> Representation:
    """Map a Marengo ``embeddingOption`` to a canonical representation.

    **A missing option is a hard failure, not a default.** Every family Marengo
    returns for one clip shares that clip's time range, so the deterministic
    document id differentiates them by representation alone. Without the tag they
    collide on one id, families are silently overwritten, and the survivor is
    attributed to the wrong representation — a corruption that looks like a
    working index.

    Args:
        option: The ``embeddingOption`` echoed on the vector.

    Returns:
        The canonical representation.

    Raises:
        TaxonomyError: The option is absent or unrecognised.
    """
    normalized = str(option or "").strip().lower()
    if not normalized:
        raise TaxonomyError(
            "vector carries no embeddingOption. Every family returned for one clip "
            "shares that clip's time range, so without this tag they collide on a "
            "single document id and all but one are silently overwritten. Refusing "
            "the batch."
        )
    try:
        return REPRESENTATION_BY_MARENGO_OPTION[normalized]
    except KeyError as exc:
        raise TaxonomyError(
            f"unknown Marengo embeddingOption {normalized!r}; expected one of "
            f"{sorted(REPRESENTATION_BY_MARENGO_OPTION)}"
        ) from exc


def granularity_for_marengo_scope(scope: str | None) -> Granularity:
    """Map a Marengo ``embeddingScope`` to a canonical granularity.

    Args:
        scope: The ``embeddingScope`` echoed on the vector.

    Returns:
        The canonical granularity.

    Raises:
        TaxonomyError: The scope is absent or unrecognised.
    """
    normalized = str(scope or "").strip().lower()
    if not normalized:
        raise TaxonomyError(
            "vector carries no embeddingScope. Clip and asset vectors for one asset "
            "differ only by granularity in the document id, so without this tag they "
            "collide. Refusing the batch."
        )
    try:
        return GRANULARITY_BY_MARENGO_SCOPE[normalized]
    except KeyError as exc:
        raise TaxonomyError(
            f"unknown Marengo embeddingScope {normalized!r}; expected one of "
            f"{sorted(GRANULARITY_BY_MARENGO_SCOPE)}"
        ) from exc


def slug_for(
    modality: Modality | str,
    representation: Representation | str,
    granularity: Granularity | str,
) -> str:
    """The canonical slug prefix for a selector tuple.

    A duplicate leading segment is collapsed, so ``(text, text, asset)`` yields
    ``text-asset`` rather than ``text-text-asset``. That collapse is why slugs are
    *declared* rather than derived — but the derivation is still what a declared
    slug is checked against (:func:`slug_is_valid`).

    Args:
        modality: Source media kind.
        representation: What was embedded.
        granularity: What the vector covers.

    Returns:
        The slug prefix a legal slug must start with.
    """
    parts = [str(modality), str(representation), str(granularity)]
    if parts[0] == parts[1]:
        parts = parts[1:]
    return "-".join(parts)


def slug_is_valid(
    slug: str,
    modality: Modality | str,
    representation: Representation | str,
    granularity: Granularity | str,
) -> bool:
    """Whether a declared slug agrees with its selector tuple.

    The rule: a slug must equal the selector tuple joined by ``-`` (duplicate
    leading segment collapsed), optionally followed by ``-{discriminator}``.

    Slugs are declared rather than purely derived for two reasons: derivation
    produces ``text-text-asset``, and it cannot name two indexes that share a
    3-tuple and differ only by dimension (a 512-d clip index and a 384-d
    shot-centroid index). The prefix rule keeps the drift protection derivation
    would have given — a route named ``text-asset`` cannot point at a video index
    — and is mechanically checkable, which is why it is a test rather than a note.

    The discriminator carries **semantic** distinction (``shot``, ``caption``) and
    never geometry: a 384 → 512 migration must not rename an index.

    Args:
        slug: The declared slug.
        modality: Source media kind.
        representation: What was embedded.
        granularity: What the vector covers.

    Returns:
        True when the slug satisfies the prefix rule.
    """
    prefix = slug_for(modality, representation, granularity)
    return slug == prefix or slug.startswith(f"{prefix}-")
