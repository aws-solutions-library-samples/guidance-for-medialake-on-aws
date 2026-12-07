"""Pydantic models for Search Index API.

Defines request models for creating and updating search indexes,
including cross-field validation for keyword and vector configurations.
"""

import math

from domain.models import IndexType, Modality, SearchIndex, SimilarityMetric, StorageBackend
from pydantic import BaseModel, Field, field_validator, model_validator

from shared_utilities.models import BaseRequest, BaseResponse

# =============================================================================
# Config Input Models
# =============================================================================


class KeywordConfigInput(BaseModel):
    """Configuration for a keyword search index."""

    schemaId: str = Field(..., min_length=1)
    schemaVersion: str | None = None
    analyzerType: str | None = None


class VectorConfigInput(BaseModel):
    """Configuration for a vector search index."""

    dimensions: int = Field(..., ge=1, le=4096)
    similarityMetric: SimilarityMetric
    modality: Modality
    modelId: str | None = None
    modelVersion: str | None = None


# =============================================================================
# Request Models
# =============================================================================


class CreateSearchIndexRequest(BaseRequest):
    """Request model for creating a search index."""

    name: str = Field(..., min_length=3, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    indexType: IndexType
    storageBackend: StorageBackend
    keywordConfig: KeywordConfigInput | None = None
    vectorConfig: VectorConfigInput | None = None

    @model_validator(mode="after")
    def validate_type_config(self) -> "CreateSearchIndexRequest":
        """Validate that the correct config is provided for the index type."""
        if self.indexType == IndexType.KEYWORD:
            if self.keywordConfig is None or not self.keywordConfig.schemaId:
                raise ValueError("keywordConfig with schemaId is required for keyword indexes")
        elif self.indexType == IndexType.VECTOR and self.vectorConfig is None:
            raise ValueError("vectorConfig is required for vector indexes")
        return self


class UpdateSearchIndexRequest(BaseRequest):
    """Request model for updating a search index."""

    name: str | None = Field(default=None, min_length=3, max_length=200)
    description: str | None = None
    version: int = Field(..., ge=1)


# =============================================================================
# Vector Ingestion Models
# =============================================================================


class VectorInput(BaseModel):
    """One embedding vector destined for a vector index.

    Attributes:
        key: Deterministic storage identity. Both backends upsert on it, so a
            re-embed of the same content replaces rather than duplicates. Built
            by ``domain.vectors.build_vector_key``; callers should not invent
            their own scheme.
        vector: The float embedding. Length must equal the index's configured
            ``dimensions`` — validated against the index record, not here, since
            only the index knows what it expects.
        metadata: Filterable metadata (search queries narrow by these).
        nonFilterableMetadata: Provenance. Kept out of the S3 Vectors 2 KB
            filterable budget so timestamps and ids cannot crowd out the keys
            queries actually filter on.
    """

    key: str = Field(..., min_length=1, max_length=1024)
    vector: list[float] = Field(..., min_length=1, max_length=4096)
    metadata: dict = Field(default_factory=dict)
    nonFilterableMetadata: dict = Field(default_factory=dict)

    @field_validator("vector")
    @classmethod
    def _components_must_be_finite(cls, value: list[float]) -> list[float]:
        """Reject NaN and ±infinity.

        Pydantic's ``list[float]`` accepts them, and JSON producers emit them
        (Python's ``json`` writes bare ``NaN``/``Infinity`` by default). A
        non-finite component makes every distance involving that vector
        meaningless, and both backends reject it at the write — so catching it at
        the boundary turns a partial batch into one clear 422.
        """
        offenders = [i for i, component in enumerate(value) if not math.isfinite(component)]
        if offenders:
            raise ValueError(
                f"vector components must be finite; positions {offenders[:5]} are NaN or infinite"
            )
        return value


class PutVectorsRequest(BaseRequest):
    """Request model for ``POST /indexes/vector-routes/{alias}/vectors``.

    The 500-vector ceiling matches the S3 Vectors ``PutVectors`` limit, so one
    accepted request maps to at most one backend call and a caller's "one call,
    N vectors" accounting stays true.
    """

    vectors: list[VectorInput] = Field(..., min_length=1, max_length=500)


class QueryVectorsRequest(BaseRequest):
    """Request model for ``POST /indexes/vector-routes/{alias}/query``.

    Takes a **vector, not text**. Embedding the query is deliberately the caller's
    job: the Indexes Service owns storage and retrieval of vectors, and making it
    embed would give it a hard dependency on the Models Service — and a second
    place where the choice of query encoder lives. A query embedded by a different
    model than the index was built with produces cosine scores that are numbers
    without being distances, which ranks confidently and wrongly, so keeping the
    encoder choice with the caller keeps it next to the model provenance it must
    match.

    ``k`` is capped at 200: the response carries one row of metadata per hit, and
    an unbounded k on a fan-out route multiplies that by the target count.
    """

    vector: list[float] = Field(..., min_length=1)
    k: int = Field(default=10, ge=1, le=200)
    #: Optional restriction, for "more like this, but only within these assets".
    asset_ids: list[str] = Field(default_factory=list, max_length=100)


# =============================================================================
# Response Models
# =============================================================================


class SearchIndexResponse(BaseResponse):
    """Full response for GET /indexes/search-indexes/{id}."""

    id: str
    name: str
    description: str | None = None
    index_type: str
    storage_backend: str
    provisioning_mode: str
    status: str
    is_system: bool
    is_default: bool
    keyword_config: dict | None = None
    vector_config: dict | None = None
    version: int
    created_at: str
    created_by: str
    updated_at: str
    updated_by: str | None = None
    #: A per-tenant content index's family and reconciler ``state``; absent on a
    #: registry record.
    family: str | None = None
    state: str | None = None

    @classmethod
    def from_domain(cls, index: "SearchIndex") -> "SearchIndexResponse":
        """Convert a SearchIndex domain model to a full response."""
        return cls.model_validate(index, from_attributes=True)


class SearchIndexSummary(BaseResponse):
    """Compact response for list endpoints.

    "Compact" means it omits the CONFIG — ``keyword_config``/``vector_config`` are the
    large fields, and a list has no use for a mapping body. It does NOT mean it omits
    the scalars a list has to render.

    ``storage_backend``, ``is_system``, ``description`` and ``updated_at`` are here because
    the list is the only place they are needed for a decision:

    - ``description`` is what makes a row identifiable. "Moments — one document per
      transcript segment, chapter or speaker turn" answers "what is this index and should I
      touch it"; the physical index name does not. Withholding it forced a round trip per
      row to render a list, which is the one thing a list endpoint exists to avoid.
    - ``storage_backend`` is a FILTER on this very endpoint (``?storageBackend=``).
      Offering a filter for a value the response withholds asks a caller to filter on
      something they cannot see.
    - ``is_system`` decides whether delete is even offered: ``delete_search_index``
      REFUSES a system record, so a UI without this field can only present a button
      that fails. It is the one field that changes what actions a row has.
    - ``updated_at`` is the answer to "did my change land", and ``created_at`` was
      already here — a created timestamp with no modified timestamp reads as "never
      changed" rather than as "not reported".

    Still omitted: ``keyword_config`` and ``vector_config``, the two genuinely large fields
    — a mapping body per row, on a page that renders none of it.
    """

    id: str
    name: str
    description: str | None = None
    index_type: str
    storage_backend: str
    status: str
    is_system: bool
    version: int
    created_at: str
    updated_at: str
    family: str | None = None
    state: str | None = None

    @classmethod
    def from_domain(cls, index: "SearchIndex") -> "SearchIndexSummary":
        """Convert a SearchIndex domain model to a summary response."""
        return cls.model_validate(index, from_attributes=True)
