"""Search index domain events — pure Python, no AWS imports."""

from dataclasses import dataclass, field
from typing import ClassVar


@dataclass
class SearchIndexCreateRequested:
    """Published when an admin requests creation of a new search index."""

    tenant_id: str = ""
    index_id: str = ""
    index_type: str = ""
    storage_backend: str = ""
    source: str = field(default="media-lake.indexes", init=False)
    detail_type: str = field(default="SearchIndexCreateRequested", init=False)
    activity: ClassVar[dict] = {
        "action": "created",
        "resource_type": "index",
        "resource_id": "index_id",
    }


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
    activity: ClassVar[dict] = {
        "action": "provisioned",
        "resource_type": "index",
        "resource_id": "index_id",
    }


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
    activity: ClassVar[dict] = {
        "action": "failed",
        "resource_type": "index",
        "resource_id": "index_id",
        "severity": "warning",
    }


@dataclass
class SearchIndexActivated:
    """Published when a deactivated search index is reactivated."""

    tenant_id: str = ""
    index_id: str = ""
    source: str = field(default="media-lake.indexes", init=False)
    detail_type: str = field(default="SearchIndexActivated", init=False)
    activity: ClassVar[dict] = {
        "action": "activated",
        "resource_type": "index",
        "resource_id": "index_id",
    }


@dataclass
class SearchIndexDeactivated:
    """Published when an active search index is deactivated."""

    tenant_id: str = ""
    index_id: str = ""
    source: str = field(default="media-lake.indexes", init=False)
    detail_type: str = field(default="SearchIndexDeactivated", init=False)
    activity: ClassVar[dict] = {
        "action": "deactivated",
        "resource_type": "index",
        "resource_id": "index_id",
    }


@dataclass
class SearchIndexDeleteRequested:
    """Published when an admin requests deletion of a search index."""

    tenant_id: str = ""
    index_id: str = ""
    source: str = field(default="media-lake.indexes", init=False)
    detail_type: str = field(default="SearchIndexDeleteRequested", init=False)
    activity: ClassVar[dict] = {
        "action": "deleted",
        "resource_type": "index",
        "resource_id": "index_id",
    }


@dataclass
class SearchIndexDeleted:
    """Published when a search index is successfully deleted."""

    tenant_id: str = ""
    index_id: str = ""
    source: str = field(default="media-lake.indexes", init=False)
    detail_type: str = field(default="SearchIndexDeleted", init=False)
    activity: ClassVar[dict] = {
        "action": "removed",
        "resource_type": "index",
        "resource_id": "index_id",
    }
