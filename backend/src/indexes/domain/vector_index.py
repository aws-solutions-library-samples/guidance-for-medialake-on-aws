"""Vector index registry entity (L2) — pure Python, no AWS imports.

One record per *physical* index. This is the declaration the store is provisioned
from, and it owns the two things a route deliberately does not: **geometry** and
**lifecycle**.

Hydrated with ``VectorIndex.model_validate(item)``; ``InternalModel.extra="ignore"``
drops the DynamoDB structural keys (PK/SK/GSI*) and storage-only attributes.

**Geometry is immutable for the life of a revision.** ``index.knn``, the
``knn_vector`` dimension, ``space_type``, engine and HNSW parameters are all
creation-time-only in OpenSearch, so ``put_mapping`` convergence — the mechanism
every other index in this repo heals with — physically cannot change any of them.
A geometry change therefore mints a new revision with a new concrete index,
backfills, and repoints the aliases. That is the whole reason revisions and the
route layer exist, and it is why :meth:`VectorIndex.with_geometry` does not exist.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, field_validator, model_validator

from shared_utilities.models import InternalModel

__all__ = [
    "VALID_INDEX_STATUS_TRANSITIONS",
    "Geometry",
    "IndexStatus",
    "OpenSearchPlacement",
    "S3VectorPlacement",
    "StorageBackend",
    "VectorIndex",
    "VectorIndexError",
    "validate_index_status_transition",
]


class VectorIndexError(ValueError):
    """Raised when a vector index record is internally inconsistent."""


class StorageBackend(StrEnum):
    """Where an index physically lives.

    Fixed for the life of an index. A "backend migration" is not a mutation of
    this field: you declare a new index in the new store and repoint the route, so
    both coexist and stay accurate through the cutover. That is also why the
    backend appears in physical names.
    """

    OPENSEARCH = "opensearch"
    S3_VECTOR = "s3_vector"


class IndexStatus(StrEnum):
    """Lifecycle status.

    ``DRAINING`` is the state the previous model had no way to express, and it is
    the entire mechanism of a zero-downtime rebuild: an index that still answers
    reads while no longer accepting writes.
    """

    #: Declared, physical index not yet created.
    DECLARED = "declared"
    #: Being created.
    PROVISIONING = "provisioning"
    #: Exists, accepts writes, served on reads.
    ACTIVE = "active"
    #: Exists and is served on reads, but accepts NO writes — the old revision
    #: during a cutover.
    DRAINING = "draining"
    #: Physical index deleted.
    RETIRED = "retired"
    #: Provisioning failed; the physical state is unknown.
    FAILED = "failed"


#: Legal status moves.
#:
#: Spelled out rather than left implicit because two of them are load-bearing:
#: ``ACTIVE -> DRAINING`` is the cutover, and ``FAILED -> DECLARED`` is the retry
#: (a failed index goes back to the start rather than pretending it is
#: provisioning). ``RETIRED`` is terminal: an ordinal is never reused, so an index
#: never comes back — a "revived" index would be a new ordinal.
VALID_INDEX_STATUS_TRANSITIONS: dict[IndexStatus, frozenset[IndexStatus]] = {
    IndexStatus.DECLARED: frozenset({IndexStatus.PROVISIONING, IndexStatus.FAILED}),
    IndexStatus.PROVISIONING: frozenset({IndexStatus.ACTIVE, IndexStatus.FAILED}),
    IndexStatus.ACTIVE: frozenset({IndexStatus.DRAINING, IndexStatus.RETIRED}),
    IndexStatus.DRAINING: frozenset({IndexStatus.ACTIVE, IndexStatus.RETIRED}),
    IndexStatus.RETIRED: frozenset(),
    IndexStatus.FAILED: frozenset({IndexStatus.DECLARED, IndexStatus.RETIRED}),
}

#: Statuses whose index may accept writes.
_WRITABLE = frozenset({IndexStatus.ACTIVE})

#: Statuses whose index may be read.
_READABLE = frozenset({IndexStatus.ACTIVE, IndexStatus.DRAINING})


def validate_index_status_transition(current: str, target: str) -> None:
    """Reject an illegal status move.

    Args:
        current: The record's current status.
        target: The requested status.

    Raises:
        VectorIndexError: Either value is not a known status, or the move is not
            permitted.
    """
    try:
        current_status = IndexStatus(current)
        target_status = IndexStatus(target)
    except ValueError as exc:
        raise VectorIndexError(
            f"unknown index status in transition {current!r} -> {target!r}; expected "
            f"values from {sorted(s.value for s in IndexStatus)}"
        ) from exc

    if target_status not in VALID_INDEX_STATUS_TRANSITIONS[current_status]:
        allowed = sorted(s.value for s in VALID_INDEX_STATUS_TRANSITIONS[current_status])
        raise VectorIndexError(
            f"cannot move a vector index from {current_status.value!r} to "
            f"{target_status.value!r}; legal targets are {allowed or 'none (terminal)'}"
        )


class Geometry(InternalModel):
    """The vector space an index was created with — immutable per revision.

    Every field here is a creation-time-only OpenSearch setting, so a change to any
    of them is a new revision rather than an update.
    """

    dimension: int = Field(..., ge=1, le=4096)
    #: Registry vocabulary (``cosine``/``l2``/``inner_product``), never the storage
    #: spelling. ``domain.taxonomy.space_type_for`` performs that translation.
    similarity_metric: str = "cosine"
    engine: str = "faiss"
    method: str = "hnsw"
    parameters: dict = Field(default_factory=dict)


class OpenSearchPlacement(InternalModel):
    """Where an OpenSearch-backed index actually sits.

    Both aliases are recorded rather than derived at read time so that a record
    remains readable even if the naming helpers change — the aliases are the
    addresses callers were handed, and a naming refactor must not retroactively
    rewrite history.
    """

    concrete_index: str
    read_alias: str
    write_alias: str
    shards: int = Field(default=1, ge=1)
    replicas: int = Field(default=1, ge=0)
    refresh_interval: str = "5s"


class S3VectorPlacement(InternalModel):
    """Where an S3-Vectors-backed index actually sits.

    No aliases: S3 Vectors has no alias concept, which is precisely why the route
    layer sits *above* OpenSearch rather than being implemented as an OpenSearch
    alias.
    """

    bucket_name: str = ""
    index_name: str


class VectorIndex(InternalModel):
    """A declared physical vector index."""

    index_id: str
    #: Global, stable, and NEVER reused — including after retirement. Reusing one
    #: would point a stale alias or a cached route target at unrelated vectors.
    ordinal: int = Field(..., ge=1)
    slug: str
    name: str = ""
    description: str = ""

    # --- selector: what this index is FOR. Mirrored onto every document. ---
    modality: str
    representation: str
    granularity: str

    geometry: Geometry

    backend: str = StorageBackend.OPENSEARCH.value
    revision: int = Field(default=1, ge=1)
    opensearch: OpenSearchPlacement | None = None
    s3_vector: S3VectorPlacement | None = None

    #: Advisory. A write from an unlisted model warns rather than failing: a
    #: legitimate model swap should not require a registry edit before the first
    #: vector can land, but an unnoticed one should not be silent either.
    expected_models: list[dict] = Field(default_factory=list)
    #: The model space this index holds (`marengo-3.0`, `marengo-3.5`, …). Mirrors
    #: `VectorRoute.embedding_space`: the width does not identify a space, so two
    #: 512-d indexes from incompatible models are told apart by this. `None` on
    #: records written before it existed.
    embedding_space: str | None = None

    status: str = IndexStatus.DECLARED.value
    is_system: bool = False
    provisioning_mode: str = "admin"

    created_at: str = ""
    created_by: str = ""
    updated_at: str = ""
    updated_by: str | None = None
    provisioned_at: str | None = None
    version: int = 1
    error_message: str | None = None

    #: Last observed count, advisory only — never a correctness input.
    document_count: int | None = None
    counts_observed_at: str | None = None

    @field_validator("index_id", "slug", "modality", "representation", "granularity")
    @classmethod
    def _require_non_blank(cls, value: str) -> str:
        """These five identify the index; a blank one makes it unroutable."""
        text = str(value or "").strip()
        if not text:
            raise ValueError("must not be blank")
        return text

    @model_validator(mode="after")
    def _placement_matches_backend(self) -> VectorIndex:
        """The placement must be the one its backend uses.

        An OpenSearch index with only an ``s3_vector`` placement (or neither) is a
        record that cannot be written to, and the failure would otherwise surface
        at the first vector rather than at declaration.
        """
        if self.backend == StorageBackend.OPENSEARCH.value:
            if self.opensearch is None:
                raise ValueError(
                    f"index {self.index_id!r} is backed by opensearch but has no "
                    "opensearch placement"
                )
        elif self.backend == StorageBackend.S3_VECTOR.value:
            if self.s3_vector is None:
                raise ValueError(
                    f"index {self.index_id!r} is backed by s3_vector but has no s3_vector placement"
                )
        else:
            raise ValueError(
                f"index {self.index_id!r} has unknown backend {self.backend!r}; expected "
                f"{sorted(b.value for b in StorageBackend)}"
            )
        return self

    @property
    def accepts_writes(self) -> bool:
        """Whether a vector may be written to this index right now.

        ``draining`` is readable but NOT writable — writing into a draining index
        at the end of a cutover is silent data loss, because the index is about to
        be retired.
        """
        return self.status in {s.value for s in _WRITABLE}

    @property
    def is_readable(self) -> bool:
        """Whether this index may be served on a read."""
        return self.status in {s.value for s in _READABLE}

    @property
    def write_target(self) -> str:
        """The address a writer should use.

        The OpenSearch write ALIAS, never the concrete index: addressing the
        concrete index would make a rebuild a caller change, which is exactly what
        the alias pair exists to prevent.

        Raises:
            VectorIndexError: The record has no usable placement.
        """
        if self.backend == StorageBackend.OPENSEARCH.value and self.opensearch:
            return self.opensearch.write_alias
        if self.backend == StorageBackend.S3_VECTOR.value and self.s3_vector:
            return self.s3_vector.index_name
        raise VectorIndexError(f"index {self.index_id!r} has no write target")

    @property
    def read_target(self) -> str:
        """The address a reader should use.

        Raises:
            VectorIndexError: The record has no usable placement.
        """
        if self.backend == StorageBackend.OPENSEARCH.value and self.opensearch:
            return self.opensearch.read_alias
        if self.backend == StorageBackend.S3_VECTOR.value and self.s3_vector:
            return self.s3_vector.index_name
        raise VectorIndexError(f"index {self.index_id!r} has no read target")

    @property
    def selector(self) -> tuple[str, str, str, int]:
        """The 4-part route selector this index satisfies.

        ``dimension`` is part of it because a caller always knows its vector width,
        and a 384-d query vector cannot address a 512-d index — so width is not
        incidental metadata, it is part of "which vector space am I asking about".
        """
        return (self.modality, self.representation, self.granularity, self.geometry.dimension)
