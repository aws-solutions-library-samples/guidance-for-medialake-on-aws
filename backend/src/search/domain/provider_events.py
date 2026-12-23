"""Search-provider lifecycle events.

Dataclasses rather than dicts because ``publish_event`` derives the EventBridge
``Source`` and ``DetailType`` from ``source`` / ``detail_type`` and serialises the
rest; a loose dict would publish with no routing and be silently undeliverable.

Three INTENT events cross from the API to the provisioning worker inside the same
domain — an event rather than a call because CreateKnowledgeBase takes minutes to
reach ACTIVE and the API answers inside API Gateway's envelope. Three OUTCOME events
are published by the worker for Activity/Notifications consumers.

Detail-type strings come from ``shared_utilities.EventTypes``; the CDK rule uses the
mirror in ``constants._services.search`` and a test pins the two together.

This module is pure: no AWS imports.

"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar

from shared_utilities import EventTypes

SOURCE = "media-lake.search"


@dataclass
class SearchProviderRequested:
    """An operator added a provider; create the KB, its data source, and start syncing."""

    tenant_id: str = ""
    provider_id: str = ""
    performed_by: str = ""
    source: str = field(default=SOURCE, init=False)
    detail_type: str = field(default=EventTypes.SEARCH_PROVIDER_REQUESTED, init=False)
    activity: ClassVar[dict] = {
        "action": "added",
        "resource_type": "search_provider",
        "resource_id": "provider_id",
        "actor_id": "performed_by",
    }


@dataclass
class SearchProviderDeletionRequested:
    """An operator removed a provider; tear the KB down and release the tenant's slot."""

    tenant_id: str = ""
    provider_id: str = ""
    performed_by: str = ""
    source: str = field(default=SOURCE, init=False)
    detail_type: str = field(default=EventTypes.SEARCH_PROVIDER_DELETION_REQUESTED, init=False)
    activity: ClassVar[dict] = {
        "action": "removed",
        "resource_type": "search_provider",
        "resource_id": "provider_id",
        "actor_id": "performed_by",
    }


@dataclass
class SearchProviderSyncRequested:
    """Start an ingestion job, or — with no ``performed_by`` — poll the one in flight.

    The worker re-publishes this to itself while a job is running, so status
    converges without a schedule and without the API polling Bedrock on read.
    """

    tenant_id: str = ""
    provider_id: str = ""
    performed_by: str = ""
    #: When set, the worker checks THIS job rather than starting a new one.
    poll_job_id: str = ""
    source: str = field(default=SOURCE, init=False)
    detail_type: str = field(default=EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED, init=False)
    #: Doubles as the worker's self-repost poll tick while a job runs, so a
    #: declaration here would log one activity row per status check, not per act.
    activity: ClassVar[None] = None


@dataclass
class SearchProviderReady:
    tenant_id: str = ""
    provider_id: str = ""
    knowledge_base_id: str = ""
    documents_indexed: int = 0
    source: str = field(default=SOURCE, init=False)
    detail_type: str = field(default=EventTypes.SEARCH_PROVIDER_READY, init=False)
    activity: ClassVar[dict] = {
        "action": "enabled",
        "resource_type": "search_provider",
        "resource_id": "provider_id",
    }


@dataclass
class SearchProviderFailed:
    tenant_id: str = ""
    provider_id: str = ""
    stage: str = ""  # create_knowledge_base | create_data_source | ingestion
    error: str = ""
    source: str = field(default=SOURCE, init=False)
    detail_type: str = field(default=EventTypes.SEARCH_PROVIDER_FAILED, init=False)
    activity: ClassVar[dict] = {
        "action": "failed",
        "resource_type": "search_provider",
        "resource_id": "provider_id",
        "severity": "warning",
    }


@dataclass
class SearchProviderDeleted:
    tenant_id: str = ""
    provider_id: str = ""
    knowledge_base_id: str = ""
    source: str = field(default=SOURCE, init=False)
    detail_type: str = field(default=EventTypes.SEARCH_PROVIDER_DELETED, init=False)
    activity: ClassVar[dict] = {
        "action": "deleted",
        "resource_type": "search_provider",
        "resource_id": "provider_id",
    }
