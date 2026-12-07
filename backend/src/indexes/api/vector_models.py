"""Request/response models for the vector plane API.

The API boundary is **camelCase** (``BaseRequest``/``BaseResponse`` carry
``alias_generator=to_camel``); storage and domain are snake_case. These models are
where that translation happens, and nowhere else.

Two shapes here exist to make a whole class of mistake unrepresentable rather than
merely validated:

* :class:`DeclareVectorIndexRequest` has **no geometry-mutating sibling**. Every
  geometry field is a creation-time-only OpenSearch setting, so an update model that
  accepted one would record a geometry the physical index does not have — and the
  next reader would trust the record. A geometry change is ``POST /revisions``.
* :class:`ReplaceTargetsRequest` carries ``targets``, ``writeIndexId`` and
  ``queryStrategy`` **together**, because they are one decision. Splitting them
  across calls leaves a window where a route names a write target that is no longer
  in its target list.
"""

from __future__ import annotations

from typing import Any

from domain.taxonomy import Granularity, Modality, Representation, SimilarityMetric
from domain.vector_index import VectorIndex
from domain.vector_route import QueryStrategy, TargetKind, TargetRole, VectorRoute
from pydantic import BaseModel, Field

from shared_utilities.models import BaseRequest, BaseResponse

__all__ = [
    "DeclareVectorIndexRequest",
    "GeometryInput",
    "GeometryResponse",
    "MintRevisionRequest",
    "ReplaceTargetsRequest",
    "RouteTargetInput",
    "RouteTargetResponse",
    "UpdateVectorIndexRequest",
    "VectorIndexResponse",
    "VectorRouteRequest",
    "VectorRouteResponse",
]


# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------


class GeometryInput(BaseModel):
    """The vector space an index is created with — immutable once provisioned."""

    dimension: int = Field(..., ge=1, le=4096)
    similarityMetric: SimilarityMetric = SimilarityMetric.COSINE
    engine: str = "faiss"
    method: str = "hnsw"
    parameters: dict[str, Any] = Field(default_factory=dict)


class DeclareVectorIndexRequest(BaseRequest):
    """Declare a new vector index.

    ``ordinal`` is deliberately absent: it is allocated server-side from a
    monotonic counter and is never reused, so letting a caller choose one would let
    two indexes claim the same physical address.
    """

    slug: str = Field(..., min_length=3, max_length=120, pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")
    name: str = Field(..., min_length=3, max_length=200)
    description: str = Field(default="", max_length=2000)
    modality: Modality
    representation: Representation
    granularity: Granularity
    geometry: GeometryInput
    backend: str = "opensearch"
    #: The model space the index holds (`marengo-3.5`). Optional; see
    #: `VectorIndex.embedding_space`.
    embeddingSpace: str | None = Field(
        default=None, max_length=64, pattern=r"^[a-z0-9]+([.-][a-z0-9]+)*$"
    )
    shards: int = Field(default=1, ge=1, le=64)
    replicas: int = Field(default=1, ge=0, le=8)


class UpdateVectorIndexRequest(BaseRequest):
    """Update the only three mutable fields on an index record.

    **There is no geometry field, and that is the contract.** ``dimension``,
    ``similarityMetric``, ``engine``, ``method`` and the HNSW parameters are all
    creation-time-only in OpenSearch — ``put_mapping`` convergence physically cannot
    change any of them — so accepting them here would let a record drift from the
    index it describes with nothing to detect it.

    ``replicas`` is present because it is the one placement value OpenSearch
    genuinely accepts on a live index.
    """

    name: str | None = Field(default=None, min_length=3, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    replicas: int | None = Field(default=None, ge=0, le=8)
    version: int = Field(..., ge=1)


class MintRevisionRequest(BaseRequest):
    """Mint the next revision of an index, optionally with a new geometry.

    This is the *only* path to a geometry change, and it works by creating a new
    concrete index rather than mutating the old one — which is why it is a POST to a
    sub-collection and not a PATCH.
    """

    geometry: GeometryInput | None = None
    version: int = Field(..., ge=1)


class RouteTargetInput(BaseModel):
    """One physical destination behind a logical route."""

    indexId: str = Field(..., min_length=1)
    targetKind: TargetKind
    readTarget: str = ""
    writeTarget: str = ""
    role: TargetRole = TargetRole.READ_WRITE
    weight: float = 1.0


class VectorRouteRequest(BaseRequest):
    """Create a logical route.

    ``writeIndexId`` is explicit and nullable. ``None`` is meaningful — it declares a
    read-only query view, which is what a cross-index fan-out is.
    """

    alias: str = Field(..., min_length=3, max_length=120, pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")
    name: str = Field(default="", max_length=200)
    modality: Modality
    representation: Representation
    granularity: Granularity
    dimension: int = Field(..., ge=1, le=4096)
    embeddingSpace: str | None = Field(
        default=None, max_length=64, pattern=r"^[a-z0-9]+([.-][a-z0-9]+)*$"
    )
    isDefault: bool = False
    targets: list[RouteTargetInput] = Field(..., min_length=1)
    writeIndexId: str | None = None
    queryStrategy: QueryStrategy = QueryStrategy.SINGLE


class ReplaceTargetsRequest(BaseRequest):
    """Repoint a route — the cutover primitive.

    All three fields move in one request because they are one decision: repointing
    ``targets`` in a separate call from ``writeIndexId`` leaves a window in which the
    route names a write target that is no longer among its targets, and a writer
    arriving in that window has nowhere valid to go.
    """

    targets: list[RouteTargetInput] = Field(..., min_length=1)
    writeIndexId: str | None = None
    queryStrategy: QueryStrategy = QueryStrategy.SINGLE
    version: int = Field(..., ge=1)


# ---------------------------------------------------------------------------
# Responses
# ---------------------------------------------------------------------------


class GeometryResponse(BaseResponse):
    """The vector space, as returned."""

    dimension: int
    similarity_metric: str
    engine: str
    method: str
    parameters: dict[str, Any] = Field(default_factory=dict)


def _expected_model_wire(model: dict[str, Any]) -> dict[str, Any]:
    """One ``expected_models`` entry in API casing.

    The entries are stored as dicts, which ``BaseResponse`` does not re-case, so they
    are mapped here — the API is camelCase end to end and a client should not have to
    read two spellings of one field.
    """
    return {
        "modelId": model.get("model_id"),
        "modelVersion": model.get("model_version"),
        "providerId": model.get("provider_id"),
    }


class VectorIndexResponse(BaseResponse):
    """An index record, as returned.

    ``concreteIndex``/``readAlias``/``writeAlias``/``s3IndexName`` are flattened out
    of the placement block: a caller wants the address, and making them dig for which
    of two placement shapes applies would push a backend conditional into every
    consumer.
    """

    index_id: str
    ordinal: int
    slug: str
    name: str
    description: str = ""
    modality: str
    representation: str
    granularity: str
    embedding_space: str | None = None
    #: The models this index expects vectors from, each `{model_id, model_version,
    #: provider_id?}`. Exposed so an author picking an index for a search channel is
    #: handed the model the QUERY must be embedded with, rather than choosing one.
    expected_models: list[dict[str, Any]] = Field(default_factory=list)
    geometry: GeometryResponse
    backend: str
    revision: int
    status: str
    is_system: bool
    provisioning_mode: str
    concrete_index: str | None = None
    read_alias: str | None = None
    write_alias: str | None = None
    s3_index_name: str | None = None
    shards: int | None = None
    replicas: int | None = None
    accepts_writes: bool
    is_readable: bool
    created_at: str = ""
    created_by: str = ""
    updated_at: str = ""
    updated_by: str | None = None
    provisioned_at: str | None = None
    version: int
    error_message: str | None = None

    @classmethod
    def from_domain(cls, index: VectorIndex) -> VectorIndexResponse:
        """Project a domain record onto the API shape."""
        placement = index.opensearch
        return cls(
            index_id=index.index_id,
            ordinal=index.ordinal,
            slug=index.slug,
            name=index.name,
            description=index.description,
            modality=index.modality,
            representation=index.representation,
            granularity=index.granularity,
            embedding_space=index.embedding_space,
            expected_models=[_expected_model_wire(m) for m in (index.expected_models or [])],
            geometry=GeometryResponse(
                dimension=index.geometry.dimension,
                similarity_metric=index.geometry.similarity_metric,
                engine=index.geometry.engine,
                method=index.geometry.method,
                parameters=index.geometry.parameters,
            ),
            backend=index.backend,
            revision=index.revision,
            status=index.status,
            is_system=index.is_system,
            provisioning_mode=index.provisioning_mode,
            concrete_index=placement.concrete_index if placement else None,
            read_alias=placement.read_alias if placement else None,
            write_alias=placement.write_alias if placement else None,
            s3_index_name=index.s3_vector.index_name if index.s3_vector else None,
            shards=placement.shards if placement else None,
            replicas=placement.replicas if placement else None,
            # Derived rather than left to the caller: the draining state is readable
            # and NOT writable, and a consumer that inferred writability from
            # `status == "active"` would be right today and wrong the moment another
            # status joins the writable set.
            accepts_writes=index.accepts_writes,
            is_readable=index.is_readable,
            created_at=index.created_at,
            created_by=index.created_by,
            updated_at=index.updated_at,
            updated_by=index.updated_by,
            provisioned_at=index.provisioned_at,
            version=index.version,
            error_message=index.error_message,
        )


class RouteTargetResponse(BaseResponse):
    """One route target, as returned."""

    index_id: str
    target_kind: str
    read_target: str = ""
    write_target: str = ""
    role: str
    weight: float = 1.0


class VectorRouteResponse(BaseResponse):
    """A route record, as returned."""

    route_id: str
    alias: str
    name: str = ""
    modality: str
    representation: str
    granularity: str
    dimension: int
    embedding_space: str | None = None
    is_default: bool
    targets: list[RouteTargetResponse]
    write_index_id: str | None = None
    query_strategy: str
    status: str
    is_system: bool
    created_at: str = ""
    created_by: str = ""
    updated_at: str = ""
    updated_by: str | None = None
    version: int

    @classmethod
    def from_domain(cls, route: VectorRoute) -> VectorRouteResponse:
        """Project a domain record onto the API shape."""
        return cls(
            route_id=route.route_id,
            alias=route.alias,
            name=route.name,
            modality=route.modality,
            representation=route.representation,
            granularity=route.granularity,
            dimension=route.dimension,
            embedding_space=route.embedding_space,
            is_default=route.is_default,
            targets=[
                RouteTargetResponse(
                    index_id=t.index_id,
                    target_kind=t.target_kind,
                    read_target=t.read_target,
                    write_target=t.write_target,
                    role=t.role,
                    weight=t.weight,
                )
                for t in route.targets
            ],
            write_index_id=route.write_index_id,
            query_strategy=route.query_strategy,
            status=route.status,
            is_system=route.is_system,
            created_at=route.created_at,
            created_by=route.created_by,
            updated_at=route.updated_at,
            updated_by=route.updated_by,
            version=route.version,
        )
