"""Search index domain events — pure Python, no AWS imports."""

from dataclasses import dataclass, field


@dataclass
class SearchIndexCreateRequested:
    """Published when an admin requests creation of a new search index."""

    tenant_id: str = ""
    index_id: str = ""
    index_type: str = ""
    storage_backend: str = ""
    source: str = field(default="media-lake.indexes", init=False)
    detail_type: str = field(default="SearchIndexCreateRequested", init=False)


@dataclass
class SearchIndexCreated:
    """Published when a search index is successfully provisioned."""

    tenant_id: str = ""
    index_id: str = ""
    index_type: str = ""
    storage_backend: str = ""
    physical_index_name: str = ""
    source: str = field(default="media-lake.indexes", init=False)
    detail_type: str = field(default="SearchIndexCreated", init=False)


@dataclass
class SearchIndexFailed:
    """Published when search index provisioning fails."""

    tenant_id: str = ""
    index_id: str = ""
    index_type: str = ""
    storage_backend: str = ""
    error_message: str = ""
    source: str = field(default="media-lake.indexes", init=False)
    detail_type: str = field(default="SearchIndexFailed", init=False)


@dataclass
class SearchIndexActivated:
    """Published when a deactivated search index is reactivated."""

    tenant_id: str = ""
    index_id: str = ""
    source: str = field(default="media-lake.indexes", init=False)
    detail_type: str = field(default="SearchIndexActivated", init=False)


@dataclass
class SearchIndexDeactivated:
    """Published when an active search index is deactivated."""

    tenant_id: str = ""
    index_id: str = ""
    source: str = field(default="media-lake.indexes", init=False)
    detail_type: str = field(default="SearchIndexDeactivated", init=False)


@dataclass
class SearchIndexDeleteRequested:
    """Published when an admin requests deletion of a search index."""

    tenant_id: str = ""
    index_id: str = ""
    source: str = field(default="media-lake.indexes", init=False)
    detail_type: str = field(default="SearchIndexDeleteRequested", init=False)


@dataclass
class SearchIndexDeleted:
    """Published when a search index is successfully deleted."""

    tenant_id: str = ""
    index_id: str = ""
    source: str = field(default="media-lake.indexes", init=False)
    detail_type: str = field(default="SearchIndexDeleted", init=False)


@dataclass
class DriftSummary:
    """Summary of mapping differences between schema versions."""

    new_fields: list[str] = field(default_factory=list)
    type_changes: list[str] = field(default_factory=list)
    removed_fields: list[str] = field(default_factory=list)


@dataclass
class SearchIndexMappingDriftDetected:
    """Published when a schema update causes mapping drift on a keyword index."""

    tenant_id: str = ""
    index_id: str = ""
    schema_id: str = ""
    previous_schema_version: str = ""
    new_schema_version: str = ""
    drift_summary: DriftSummary = field(default_factory=DriftSummary)
    source: str = field(default="media-lake.indexes", init=False)
    detail_type: str = field(default="SearchIndexMappingDriftDetected", init=False)
