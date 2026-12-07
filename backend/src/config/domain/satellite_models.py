"""Satellite domain models — pure Python, no AWS imports.

Defines enums and Pydantic models for satellite region/account management,
cross-account registration, regional capabilities, and proxy configuration.

Per the snake_case backend refactor spec (Config is a Simple_Domain), the
storage/domain models inherit from ``InternalModel`` (no alias translation)
and do not need a ``from_dynamo_item()`` classmethod — callers hydrate via
``Model.model_validate(item)`` directly from snake_case-keyed DynamoDB items.
"""

from enum import StrEnum
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from shared_utilities.models import InternalModel

# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class SatelliteType(StrEnum):
    """Classification of satellite by region/account relationship to primary."""

    SAME_ACCOUNT = "same-account"
    CROSS_ACCOUNT_SAME_REGION = "cross-account-same-region"
    CROSS_ACCOUNT_CROSS_REGION = "cross-account-cross-region"


class SatelliteStatus(StrEnum):
    """Lifecycle status of a satellite region/account."""

    PENDING = "pending"
    VALIDATING = "validating"
    PROVISIONING = "provisioning"
    ACTIVE = "active"
    DEGRADED = "degraded"
    DECOMMISSIONING = "decommissioning"
    DECOMMISSIONED = "decommissioned"
    FAILED = "failed"


class SyncStatus(StrEnum):
    """Sync status for layers or artifacts in a satellite."""

    CURRENT = "current"
    SYNCING = "syncing"
    STALE = "stale"
    FAILED = "failed"


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

AWS_REGION_PATTERN = r"^[a-z]{2}-[a-z]+-\d+$"
AWS_ACCOUNT_ID_PATTERN = r"^\d{12}$"

#: Layers published in every satellite region. The satellite redrive Lambda
#: attaches shared-utilities and nothing else, and only its build writes the
#: ``layers/<name>/latest.zip`` the manager copies. Must match
#: infra ``LambdaLayers.SATELLITE_SYNCED_LAYERS``.
SATELLITE_LAYER_NAMES: tuple[str, ...] = ("shared-utilities",)


# ---------------------------------------------------------------------------
# Embedded / nested models
# ---------------------------------------------------------------------------


class ProxyRegionConfig(InternalModel):
    """Configuration for a proxy region deployed within a satellite."""

    region: str = Field(..., pattern=AWS_REGION_PATTERN)
    proxy_lambda_arn: str | None = None
    transfer_bucket: str | None = None
    available_services: list[str] = Field(default_factory=list)
    status: Literal["pending", "active", "error"] = "pending"


# ---------------------------------------------------------------------------
# Satellite Record
# ---------------------------------------------------------------------------


class SatelliteRecord(InternalModel):
    """A registered satellite region/account stored in Config DynamoDB.

    DynamoDB key schema (single-table design):
        PK = TENANT#{tenantId}
        SK = SATELLITE#region#{region}#account#{accountId}
    """

    satellite_id: str
    tenant_id: str
    region: str = Field(..., pattern=AWS_REGION_PATTERN)
    account_id: str = Field(..., pattern=AWS_ACCOUNT_ID_PATTERN)
    display_name: str = Field(default="", max_length=255)
    description: str = Field(default="", max_length=1000)
    type: SatelliteType
    status: SatelliteStatus = SatelliteStatus.PENDING
    managed_by: Literal["app", "cdk"] = "app"

    # Cross-account IAM (required for cross-account types)
    provisioning_role_arn: str | None = None
    execution_role_arn: str | None = None
    external_id: str | None = None

    # Deployed infrastructure
    deployed_stack_version: str | None = None
    event_bus_arn: str | None = None
    artifact_bucket: str | None = None
    pipeline_io_bucket: str | None = None
    layers: dict[str, str] = Field(default_factory=dict)

    # Sync statuses
    layer_sync_status: SyncStatus = SyncStatus.CURRENT
    artifact_sync_status: SyncStatus = SyncStatus.CURRENT

    # Proxy regions
    proxy_regions: list[ProxyRegionConfig] = Field(default_factory=list)

    # Usage counters
    #: AWS partition. Only ``aws`` is supported; the
    #: region pattern stays ``aws``-shaped until a later phase supports other partitions.
    partition: Literal["aws"] = "aws"
    #: The runtime-model location attached to this ``PLATFORM`` satellite,
    #: written only by the runtime's attach transaction. Opaque here: it holds role ARNs, an
    #: external ID and key ARNs, so no satellite response or log ever includes it.
    model_runtime: dict[str, Any] | None = None

    active_connectors: int = Field(default=0, ge=0)
    active_pipelines: int = Field(default=0, ge=0)

    # Audit
    created_by: str = ""
    created_at: str = ""
    updated_at: str = ""

    @model_validator(mode="after")
    def validate_cross_account_fields(self) -> "SatelliteRecord":
        """Cross-account satellites require IAM role ARNs and external ID."""
        if self.type in (
            SatelliteType.CROSS_ACCOUNT_SAME_REGION,
            SatelliteType.CROSS_ACCOUNT_CROSS_REGION,
        ):
            if not self.provisioning_role_arn:
                raise ValueError("provisioning_role_arn is required for cross-account satellites")
            if not self.execution_role_arn:
                raise ValueError("execution_role_arn is required for cross-account satellites")
            if not self.external_id:
                raise ValueError("external_id is required for cross-account satellites")
        return self

    @property
    def pk(self) -> str:
        """DynamoDB partition key."""
        return f"TENANT#{self.tenant_id}"

    @property
    def sk(self) -> str:
        """DynamoDB sort key."""
        return f"SATELLITE#region#{self.region}#account#{self.account_id}"

    @property
    def is_cross_account(self) -> bool:
        """Whether this satellite is in a different AWS account."""
        return self.type in (
            SatelliteType.CROSS_ACCOUNT_SAME_REGION,
            SatelliteType.CROSS_ACCOUNT_CROSS_REGION,
        )


# ---------------------------------------------------------------------------
# Cross-Account Registration
# ---------------------------------------------------------------------------


class CrossAccountRegistration(InternalModel):
    """Tracks the CF template generation and trust validation lifecycle.

    DynamoDB key schema:
        PK = TENANT#{tenantId}
        SK = REGISTRATION#{registrationId}
    """

    registration_id: str
    tenant_id: str
    target_account_id: str = Field(..., pattern=AWS_ACCOUNT_ID_PATTERN)
    regions: list[str] = Field(..., min_length=1)
    enabled_services: list[str] = Field(default_factory=lambda: ["connectors", "pipelines"])
    external_id: str
    display_name: str = ""
    template_version: str = "1.1.0"
    template_generated_at: str = ""
    template_url: str | None = None
    template_expires_at: str | None = None
    trust_role_arn: str | None = None
    execution_role_arn: str | None = None
    validated_at: str | None = None
    deployed_stack_version: str | None = None
    status: Literal["pending", "validating", "active", "failed", "expired"] = "pending"

    @field_validator("regions")
    @classmethod
    def validate_regions(cls, v: list[str]) -> list[str]:
        """Every region in the list must match the AWS region pattern."""
        import re

        for region in v:
            if not re.match(AWS_REGION_PATTERN, region):
                raise ValueError(f"Invalid AWS region format: {region}")
        return v

    @property
    def pk(self) -> str:
        """DynamoDB partition key."""
        return f"TENANT#{self.tenant_id}"

    @property
    def sk(self) -> str:
        """DynamoDB sort key."""
        return f"REGISTRATION#{self.registration_id}"


# ---------------------------------------------------------------------------
# Regional Capability
# ---------------------------------------------------------------------------


class RegionalCapability(InternalModel):
    """Per-service, per-capability, per-region availability record.

    DynamoDB key schema:
        PK = TENANT#{tenantId}
        SK = CAPABILITY#{service}#{capability}#{region}
    """

    service: str
    capability: str
    category: Literal["ai-ml", "media", "data", "third-party"]
    region: str = Field(..., pattern=AWS_REGION_PATTERN)
    available: bool = True
    async_supported: bool = False
    endpoint: str | None = None
    inference_profile: str | None = None
    source: Literal["system", "tenant_override", "static"] = "system"
