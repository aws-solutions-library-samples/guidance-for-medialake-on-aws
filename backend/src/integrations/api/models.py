"""Pydantic API models for the Integrations Service.

Response models inherit from ``BaseResponse`` which applies
``alias_generator=to_camel`` so the HTTP wire format stays camelCase even
though the internal domain models (``Integration`` etc.) are pure
snake_case ``InternalModel`` instances.
"""

from datetime import datetime

from domain.models import (
    AuthMethod,
    HealthStatus,
    IntegrationScope,
    IntegrationShare,
    IntegrationStatus,
    IntegrationType,
    RotationConfig,
)
from pydantic import Field

from shared_utilities.models import BaseResponse


class IntegrationResponse(BaseResponse):
    """Wire-format response model for an integration.

    Mirrors the ``Integration`` internal domain model field-for-field. The
    ``BaseResponse`` config serializes with ``by_alias=True`` through
    ``json_response()``, so the JSON body uses camelCase (e.g. ``tenantId``,
    ``integrationId``, ``createdAt``) while this class's Python attributes
    remain snake_case.
    """

    tenant_id: str
    integration_id: str
    name: str = Field(min_length=1, max_length=100)
    display_name: str = Field(max_length=255, default="")
    description: str = Field(max_length=500, default="")
    type: IntegrationType
    provider: str | None = None
    auth_method: AuthMethod
    secret_arn: str
    secret_version: str = Field(default="v1")
    tags: list[str] = Field(default_factory=list, max_length=20)
    node_types: list[str] = Field(default_factory=list)
    allowed_hosts: list[str] = Field(default_factory=list)
    status: IntegrationStatus = IntegrationStatus.ACTIVE
    health: HealthStatus = Field(default_factory=HealthStatus)
    rotation_config: RotationConfig | None = Field(default=None)
    oauth_config: dict | None = Field(default=None)
    oauth_state: dict | None = Field(default=None)
    owner: str
    created_by: str
    scope: IntegrationScope = IntegrationScope.TENANT
    team_id: str | None = None
    shares: list[IntegrationShare] = Field(default_factory=list)
    version: int = 1
    created_at: datetime
    updated_at: datetime
