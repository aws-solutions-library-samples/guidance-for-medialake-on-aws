"""Integration Service domain events — pure Python, no AWS imports."""

from dataclasses import dataclass, field
from datetime import datetime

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


@dataclass
class HealthStatusChanged:
    """Published when an integration's health status transitions between levels."""

    integration_id: str = ""
    previous_status: str = ""
    new_status: str = ""
    error_rate: float = 0.0
    tenant_id: str = ""
    correlation_id: str = ""
    performed_by: str = ""
    occurred_at: datetime | None = None
    source: str = field(default=EventSources.INTEGRATIONS, init=False)
    detail_type: str = field(default="HealthStatusChanged", init=False)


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
