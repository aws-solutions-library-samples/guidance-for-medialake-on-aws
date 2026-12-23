"""Integration Service domain events — pure Python, no AWS imports."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import ClassVar

from shared_utilities.event_constants import EventSources


@dataclass
class IntegrationCreated:
    """Published when a new integration is created."""

    integration_id: str = ""
    integration_name: str = ""
    type: str = ""
    auth_method: str = ""
    tenant_id: str = ""
    correlation_id: str = ""
    performed_by: str = ""
    occurred_at: datetime | None = None
    source: str = field(default=EventSources.INTEGRATIONS, init=False)
    detail_type: str = field(default="IntegrationCreated", init=False)
    activity: ClassVar[dict] = {
        "action": "created",
        "resource_type": "integration",
        "resource_id": "integration_id",
        "resource_label": "integration_name",
        "actor_id": "performed_by",
    }


@dataclass
class IntegrationUpdated:
    """Published when an integration's metadata or credentials are updated."""

    integration_id: str = ""
    integration_name: str = ""
    changed_fields: list[str] = field(default_factory=list)
    tenant_id: str = ""
    correlation_id: str = ""
    performed_by: str = ""
    occurred_at: datetime | None = None
    source: str = field(default=EventSources.INTEGRATIONS, init=False)
    detail_type: str = field(default="IntegrationUpdated", init=False)
    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "integration",
        "resource_id": "integration_id",
        "resource_label": "integration_name",
        "actor_id": "performed_by",
    }


@dataclass
class IntegrationDeleted:
    """Published when an integration is soft-deleted."""

    integration_id: str = ""
    integration_name: str = ""
    tenant_id: str = ""
    correlation_id: str = ""
    performed_by: str = ""
    occurred_at: datetime | None = None
    source: str = field(default=EventSources.INTEGRATIONS, init=False)
    detail_type: str = field(default="IntegrationDeleted", init=False)
    activity: ClassVar[dict] = {
        "action": "deleted",
        "resource_type": "integration",
        "resource_id": "integration_id",
        "resource_label": "integration_name",
        "actor_id": "performed_by",
    }


@dataclass
class CredentialRotated:
    """Published when integration credentials are rotated."""

    integration_id: str = ""
    previous_version: str = ""
    new_version: str = ""
    tenant_id: str = ""
    correlation_id: str = ""
    performed_by: str = ""
    occurred_at: datetime | None = None
    #: Why, when it is not a person's rotation: ``oauth_sign_in`` after a sign-in.
    reason: str = ""
    source: str = field(default=EventSources.INTEGRATIONS, init=False)
    detail_type: str = field(default="CredentialRotated", init=False)
    activity: ClassVar[dict] = {
        "action": "rotated",
        "resource_type": "credential",
        "resource_id": "integration_id",
        "actor_id": "performed_by",
    }


@dataclass
class CredentialAccessed:
    """Published when credentials are accessed via the internal API."""

    integration_id: str = ""
    consumer_service: str = ""
    pipeline_execution_id: str | None = None
    node_id: str | None = None
    tenant_id: str = ""
    correlation_id: str = ""
    performed_by: str = ""
    occurred_at: datetime | None = None
    source: str = field(default=EventSources.INTEGRATIONS, init=False)
    detail_type: str = field(default="CredentialAccessed", init=False)
    # Machine-to-machine credential fetch (per pipeline-node execution); the
    # security trail is the integration audit record, not the activity page.
    activity: ClassVar[None] = None


@dataclass
class RotationReminderDue:
    """Published when a rotation reminder is due for an integration."""

    integration_id: str = ""
    integration_name: str = ""
    days_until_rotation: int = 0
    next_rotation_at: datetime | None = None
    tenant_id: str = ""
    correlation_id: str = ""
    performed_by: str = ""
    occurred_at: datetime | None = None
    source: str = field(default=EventSources.INTEGRATIONS, init=False)
    detail_type: str = field(default="RotationReminderDue", init=False)
    # Scheduler-emitted notification trigger for the Notifications Service; the
    # resulting notification is the user-visible surface, and it repeats per
    # reminder threshold rather than recording an act on the integration.
    activity: ClassVar[None] = None
