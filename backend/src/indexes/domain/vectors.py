"""Vector ingestion domain logic — pure Python, no AWS imports.

Owns everything about a vector write that does not depend on which backend
stores it: key construction, metadata partitioning, dimension and cap
validation, and batch sizing. The infra layer translates the validated result
into an S3 Vectors ``PutVectors`` call or an OpenSearch ``_bulk`` body.

Two invariants live here because getting either wrong is silent rather than
loud:

* **Deterministic keys.** Re-running an embedding pipeline over the same asset
  must overwrite the previous vectors, not add a second copy. Both backends
  upsert by key, so a deterministic key is the entire idempotency mechanism —
  and a key built from anything incidental (a timestamp, a run id) turns every
  re-embed into duplicate search hits that look like a relevance bug.

* **Metadata partitioning.** S3 Vectors caps *filterable* metadata at 2 KB per
  vector and allows at most 10 distinct non-filterable keys per index. Anything
  a query filters on must be filterable; anything else must not be, or it eats
  the filter budget. Provenance (timestamps, pipeline ids) is therefore
  deliberately non-filterable.

"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "FILTERABLE_METADATA_LIMIT_BYTES",
    "MAX_VECTORS_PER_REQUEST",
    "MAX_VECTORS_PER_BACKEND_CALL",
    "VectorMetadataTooLargeError",
    "VectorRecord",
    "VectorValidationError",
    "batch_vectors",
    "build_vector_key",
    "normalize_vector_records",
    "validate_dimensions",
]


#: Vectors accepted in one ingestion API request.
#:
#: Matched to the S3 Vectors ``PutVectors`` cap so one accepted request maps to
#: at most one backend call per storage type — no hidden fan-out, and a caller's
#: "one call, N vectors" accounting stays true.
MAX_VECTORS_PER_REQUEST = 500

#: Vectors sent in one backend call. Same cap; named separately so the request
#: limit can be lowered independently (e.g. for payload-size reasons) without
#: silently changing backend batching.
MAX_VECTORS_PER_BACKEND_CALL = 500

#: S3 Vectors filterable-metadata budget per vector.
FILTERABLE_METADATA_LIMIT_BYTES = 2048

#: Metadata keys that must stay filterable — every one of them is something a
#: search query narrows by. ``asset_id`` joins a hit back to its asset,
#: ``modality`` and ``representation_id`` scope which rendition matched,
#: ``start_ms``/``end_ms`` produce the timecode of a clip hit, and the model
#: pair makes a staged model migration filterable instead of requiring a
#: full re-index.
#:
#: ``segment_id``, ``status`` and ``is_latest_version`` are the vector channel's
#: prerequisites. The two lifecycle keys must filter BEFORE
#: retrieval: KNN returns a fixed top-K, so removing a trashed or superseded row
#: afterwards shrinks the page instead of deepening it, and a page can arrive
#: empty while matching rows exist further down the neighbour list.
#: ``segment_id`` is attribution — fusion joins on the interval, but a hit that
#: cannot name its own row cannot be drilled into or deduplicated.
#:
#: This set is a DECLARATION, not an allowlist: the partition below is by
#: exclusion against :data:`NON_FILTERABLE_KEYS`, so an unknown key is already
#: filterable. What actually decides whether a key can be *queried* is the
#: OpenSearch index mapping, which must declare each of these explicitly —
#: dynamic mapping would store ``status`` as analysed text and
#: ``is_latest_version`` as something a ``term`` filter cannot match.
FILTERABLE_KEYS: frozenset[str] = frozenset(
    {
        "asset_id",
        "modality",
        "representation_id",
        "start_ms",
        "end_ms",
        "model_id",
        "model_version",
        "segment_id",
        "status",
        "is_latest_version",
    }
)

#: Provenance keys deliberately kept OUT of the filter budget. Useful for
#: debugging a bad batch, never used to narrow a query.
NON_FILTERABLE_KEYS: frozenset[str] = frozenset(
    {"embedded_at", "pipeline_id", "execution_id", "node_run_id", "job_id"}
)


class VectorValidationError(ValueError):
    """Raised when a vector payload cannot be stored as given."""


class VectorMetadataTooLargeError(VectorValidationError):
    """Raised when a vector's filterable metadata exceeds the backend budget."""


@dataclass
class VectorRecord:
    """One vector ready to be written to a backend.

    Attributes:
        key: Deterministic, backend-agnostic identity. Both backends upsert on
            it, so re-writing the same key replaces rather than duplicates.
        vector: The float embedding.
        metadata: Filterable metadata (queries narrow by these).
        non_filterable_metadata: Provenance, excluded from the filter budget.
    """

    key: str
    vector: list[float]
    metadata: dict[str, Any] = field(default_factory=dict)
    non_filterable_metadata: dict[str, Any] = field(default_factory=dict)


def build_vector_key(
    asset_id: str,
    *,
    representation_id: str | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    embedding_set_id: str | None = None,
    segment_id: str | None = None,
    embedding_option: str | None = None,
) -> str:
    """Build the deterministic storage key for one vector.

    THE KEY IS THE IDENTITY OF A VECTOR. Both backends upsert on it, so two
    genuinely different embeddings sharing a key means one silently overwrites
    the other, and re-embedding the same content must reproduce the same key or a
    re-run accumulates near-duplicates instead of replacing in place.

    Component order (each present only when supplied)::

        {asset_id}
          #rep:{representation_id}
          #set:{embedding_set_id}
          #seg:{start_ms}-{end_ms}
          #unit:{segment_id}
          #opt:{embedding_option}

    ``asset_id`` stays the PREFIX because delete-by-asset is a key-prefix sweep —
    ``ListVectors`` accepts neither a key prefix nor a metadata filter, so any axis
    placed ahead of the asset would make deletion walk the whole index.

    **This mirrors the two pipeline nodes byte for byte.** ``generate-embeddings``
    and ``store-embeddings`` are separately bundled extensions and cannot import
    from this package, so the rule is necessarily implemented three times; what
    must not happen is the three DISAGREEING. They previously did — this helper
    emitted ``#kind:`` before ``#seg:`` for the same axis the nodes emit as
    ``#opt:`` after it, so the "official" builder produced keys that collided with
    nothing the pipeline had written. It is spelled ``#opt:`` here, matching the
    ``embeddingOption`` the Models Service reports, rather than the ``embedding
    kind`` of the playback design: one name for one axis, everywhere.

    A clip key needs both bounds. Half a range cannot be stored as a searchable
    timecode, and inventing the missing bound (from the next clip's start, say)
    would fabricate data — so a one-sided range degrades to the rendition key
    rather than producing a key that lies about its coverage.

    ``#unit:`` is the text lane's row identity and is **optional on purpose.** The
    vector lane's grain is deliberately decoupled from the segment lane's: a model that windows its own clips has no segment to name, and forcing
    the axis would mean inventing one. It is supplied when a producer embedded a
    KNOWN unit, and then it is what keeps two units sharing one interval from
    collapsing onto a byte-identical key — the ``#opt:`` axis does not
    cover that case, since it separates the several embeddings of ONE range from
    each other, not two different rows that happen to span the same range.

    ``embedding_set_id`` is the provenance component: the set id is
    deterministic over model and version, so without it two models writing the same
    range into one index overwrite each other — a relevance bug with no error
    anywhere.

    Args:
        asset_id: The asset the vector belongs to.
        representation_id: The rendition that was embedded, when known.
        start_ms: Clip start offset in milliseconds (GLOBAL source time).
        end_ms: Clip end offset in milliseconds (GLOBAL source time).
        embedding_set_id: Deterministic EmbeddingSet identity.
        segment_id: The text-lane row that was embedded, when the producer knows it.
        embedding_option: WHICH embedding a clip-scoped model returned for that
            range. Marengo returns several per clip (``visual``, ``audio``,
            ``transcription``) all sharing one time range; without this axis they
            collapse onto one key and the write fails as a duplicate.

    Returns:
        The storage key.

    Raises:
        VectorValidationError: If ``asset_id`` is empty, or a clip range is
            inverted.
    """
    if not asset_id:
        raise VectorValidationError("asset_id is required to build a vector key")

    key = asset_id
    if representation_id:
        key = f"{key}#rep:{representation_id}"
    if embedding_set_id:
        key = f"{key}#set:{embedding_set_id}"

    if start_ms is not None and end_ms is not None:
        if end_ms < start_ms:
            raise VectorValidationError(
                f"clip range is inverted for asset '{asset_id}': "
                f"start_ms={start_ms} > end_ms={end_ms}"
            )
        key = f"{key}#seg:{start_ms}-{end_ms}"

    if segment_id:
        key = f"{key}#unit:{segment_id}"
    # Normalized exactly as the two nodes normalize it. `"Visual"` and `"visual"`
    # are the same embedding, and a helper that preserved case would produce a
    # second key for it — which is the divergence this mirror exists to prevent,
    # reintroduced one field further in.
    option = str(embedding_option or "").strip().lower()
    if option:
        key = f"{key}#opt:{option}"

    return key


def validate_dimensions(records: list[VectorRecord], expected: int) -> None:
    """Reject any vector whose length differs from the index's dimension.

    Checked before the first backend call rather than per call, so a batch with
    one bad vector writes nothing instead of writing a partial batch that a
    later reader cannot distinguish from complete.

    Both backends would also reject a mismatch, but their errors name neither
    the vector nor the expected size — this one names both, plus how many other
    vectors share the defect, which is the difference between "the model changed
    dimension" and "one item came back empty".

    Args:
        records: Vectors about to be written.
        expected: Dimension the target index was created with.

    Raises:
        VectorValidationError: If any vector's length differs.
    """
    offenders = [(r.key, len(r.vector)) for r in records if len(r.vector) != expected]
    if not offenders:
        return

    sample = ", ".join(f"{key} (dim={dim})" for key, dim in offenders[:3])
    more = f" and {len(offenders) - 3} more" if len(offenders) > 3 else ""
    raise VectorValidationError(
        f"{len(offenders)} of {len(records)} vectors do not match the index dimension "
        f"{expected}: {sample}{more}"
    )


def _filterable_size(metadata: dict[str, Any]) -> int:
    """Serialized byte size of filterable metadata, as the backend measures it."""
    return len(json.dumps(metadata, separators=(",", ":"), default=str).encode("utf-8"))


def normalize_vector_records(
    raw_vectors: list[dict[str, Any]],
    *,
    enforce_filterable_limit: bool,
) -> list[VectorRecord]:
    """Validate and split incoming vector payloads into filterable/provenance halves.

    Keys are partitioned by :data:`FILTERABLE_KEYS` / :data:`NON_FILTERABLE_KEYS`
    rather than by whatever the caller labelled them, so a caller cannot spend
    the filter budget on provenance by accident. Unknown keys default to
    filterable — a caller adding a domain-specific key almost always wants to
    query by it, and the size check below is what keeps that safe.

    Args:
        raw_vectors: Wire payloads: ``{key, vector, metadata?,
            nonFilterableMetadata?}``.
        enforce_filterable_limit: Apply the S3 Vectors 2 KB filterable cap.
            OpenSearch has no equivalent limit, so enforcing it there would
            reject writes the backend accepts.

    Returns:
        Validated records in input order.

    Raises:
        VectorValidationError: Empty batch, over-large batch, missing or
            non-numeric vector, or missing key.
        VectorMetadataTooLargeError: Filterable metadata over budget.
    """
    if not raw_vectors:
        raise VectorValidationError("at least one vector is required")
    if len(raw_vectors) > MAX_VECTORS_PER_REQUEST:
        raise VectorValidationError(
            f"{len(raw_vectors)} vectors exceeds the per-request maximum of "
            f"{MAX_VECTORS_PER_REQUEST}; split the batch"
        )

    records: list[VectorRecord] = []
    for position, raw in enumerate(raw_vectors):
        key = str(raw.get("key") or "").strip()
        if not key:
            raise VectorValidationError(f"vector at position {position} has no key")

        vector = raw.get("vector")
        if not isinstance(vector, list) or not vector:
            raise VectorValidationError(f"vector '{key}' must carry a non-empty list of numbers")
        try:
            floats = [float(value) for value in vector]
        except (TypeError, ValueError) as exc:
            raise VectorValidationError(f"vector '{key}' contains a non-numeric component") from exc
        # NaN and ±inf survive `float()`, and both backends reject them at the
        # write. Catching them here keeps the whole batch a single rejection
        # instead of a partial write followed by a backend error — the same
        # reason the dimension check lives in this function.
        if not all(math.isfinite(value) for value in floats):
            raise VectorValidationError(
                f"vector '{key}' contains a non-finite component (NaN or infinity); "
                "an embedding must be finite to be comparable by distance"
            )

        supplied = dict(raw.get("metadata") or {})
        supplied_non_filterable = dict(raw.get("nonFilterableMetadata") or {})

        filterable: dict[str, Any] = {}
        non_filterable: dict[str, Any] = dict(supplied_non_filterable)
        for meta_key, meta_value in supplied.items():
            if meta_value is None:
                continue
            if meta_key in NON_FILTERABLE_KEYS:
                non_filterable[meta_key] = meta_value
            else:
                filterable[meta_key] = meta_value

        if enforce_filterable_limit:
            size = _filterable_size(filterable)
            if size > FILTERABLE_METADATA_LIMIT_BYTES:
                raise VectorMetadataTooLargeError(
                    f"vector '{key}' has {size} bytes of filterable metadata, over the "
                    f"{FILTERABLE_METADATA_LIMIT_BYTES}-byte limit; move descriptive "
                    "fields to nonFilterableMetadata"
                )

        records.append(
            VectorRecord(
                key=key,
                vector=floats,
                metadata=filterable,
                non_filterable_metadata=non_filterable,
            )
        )

    return records


def batch_vectors(
    records: list[VectorRecord],
    size: int = MAX_VECTORS_PER_BACKEND_CALL,
) -> list[list[VectorRecord]]:
    """Split records into backend-sized batches, preserving order.

    Args:
        records: Validated records.
        size: Maximum records per batch.

    Returns:
        Batches in input order. An empty input yields an empty list, so a caller
        can iterate without a length check.

    Raises:
        VectorValidationError: If ``size`` is not positive.
    """
    if size <= 0:
        raise VectorValidationError("batch size must be positive")
    return [records[i : i + size] for i in range(0, len(records), size)]
