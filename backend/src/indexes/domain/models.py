"""Search index domain models — pure Python, no AWS imports.

Entities are hydrated with ``Model.model_validate(item)`` directly — no ``from_dynamo_item()``
method is needed because ``InternalModel.extra="ignore"`` drops structural
keys (PK, SK, GSI*PK, GSI*SK) and any other DynamoDB storage-only attributes
automatically.
"""

from __future__ import annotations

from enum import StrEnum

from shared_utilities.models import InternalModel


class IndexType(StrEnum):
    """Type of search index."""

    KEYWORD = "keyword"
    VECTOR = "vector"


class StorageBackend(StrEnum):
    """Physical storage backend for the index."""

    OPENSEARCH = "opensearch"
    S3_VECTOR = "s3_vector"


class IndexStatus(StrEnum):
    """Lifecycle status of a search index."""

    PENDING = "pending"
    CREATING = "creating"
    ACTIVE = "active"
    FAILED = "failed"
    DEACTIVATED = "deactivated"
    DELETING = "deleting"
    DELETED = "deleted"


class Modality(StrEnum):
    """Vector embedding modality."""

    VIDEO = "video"
    IMAGE = "image"
    AUDIO = "audio"
    TEXT = "text"


class SimilarityMetric(StrEnum):
    """Distance metric for vector similarity search."""

    L2 = "l2"
    COSINE = "cosine"
    EUCLIDEAN = "euclidean"


class ProvisioningMode(StrEnum):
    """How the index was provisioned."""

    SYSTEM = "system"
    ADMIN = "admin"


VALID_STATUS_TRANSITIONS: dict[IndexStatus, set[IndexStatus]] = {
    IndexStatus.PENDING: {IndexStatus.CREATING},
    IndexStatus.CREATING: {IndexStatus.ACTIVE, IndexStatus.FAILED},
    IndexStatus.ACTIVE: {IndexStatus.DEACTIVATED, IndexStatus.DELETING},
    IndexStatus.FAILED: {IndexStatus.PENDING},
    IndexStatus.DEACTIVATED: {IndexStatus.ACTIVE, IndexStatus.DELETING},
    IndexStatus.DELETING: {IndexStatus.DELETED},
    IndexStatus.DELETED: set(),
}


class SearchIndex(InternalModel):
    """Search index domain entity — pure Python, no AWS imports.

    Hydrated via ``SearchIndex.model_validate(item)`` where ``item`` is a
    DynamoDB record whose business-attribute keys are already snake_case.
    ``InternalModel.extra="ignore"`` drops structural keys (PK/SK/GSI*) and
    storage-only attributes (tenant_id, entity_type, ttl) automatically.
    """

    id: str
    name: str
    description: str = ""
    index_type: str = "keyword"
    storage_backend: str = "opensearch"
    provisioning_mode: str = "admin"
    status: str = "pending"
    is_system: bool = False
    is_default: bool = False
    keyword_config: dict | None = None
    vector_config: dict | None = None
    version: int = 1
    created_at: str = ""
    created_by: str = ""
    updated_at: str = ""
    updated_by: str | None = None
    # Operational fields used by provisioning
    physical_index_name: str | None = None
    schema_version: str | None = None
    # Set only on a per-tenant content index (``infra/content_index_listing.py``): the
    # family and the reconciler's row ``state``, which ``status`` maps coarsely.
    family: str | None = None
    state: str | None = None
