"""Pydantic models for merged configuration validation.

This module defines the models for validating the final merged configuration
after all layers (code defaults → shared base → environment overrides →
pipelines → agents) have been combined.

All models use STRICT mode (extra="forbid") to catch unexpected fields early.

Models:
    DeploymentSection: Deployment configuration
    OpenSearchConfig: OpenSearch infrastructure settings
    LambdaConfig: Lambda infrastructure settings
    InfrastructureSection: Combined infrastructure settings
    AuditSection: Audit and logging retention settings
    PipelineConfig: Individual pipeline configuration
    PipelinesSection: All pipeline configurations
    AgentConfig: Individual agent configuration
    AgentsSection: All agent configurations
    MergedConfig: Final merged configuration passed to CDK stacks

Example base-config.json:
    {
      "deployment": {
        "prefix": "ml",
        "environment": "dev",
        "enable_encryption": true,
        "enable_versioning": true,
        "enable_cloudtrail": true
      },
      "infrastructure": {
        "opensearch": {
          "engine_version": "3.3",
          "node_count": 2,
          "node_type": "t3.medium.elasticsearch",
          "volume_size_gb": 100
        ...
    }
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from config.limits import LIMIT_BOUNDS
from config.models.network_models import NetworkConfig
from config.models.yaml_models import (
    AssetVersionsConfig,
    BedrockGeography,
    ClaudeModelName,
    CloudFrontConfigYAML,
    CloudFrontGeoConfig,
    CloudFrontWafConfig,
    CognitoConfig,
    ConnectorsConfig,
    ConnectorSyncConfig,
    DownloadsConfig,
    EntitiesConfig,
    McpAccessConfig,
    MediaConvertConfig,
    NeptuneConfig,
    ReframeConfig,
    WebhooksConfig,
)
from constants import ApiGateway as _ApiGateway
from constants import OpenSearch as _OpenSearch

# Default email template values
DEFAULT_INVITATION_SUBJECT = "Welcome to Media Lake - Your Account Details"
DEFAULT_INVITATION_BODY = """Hello,

Your Media Lake account has been created.

Username: {username}
Temporary Password: {####}

Please log in and change your password on first access.

Best regards,
The Media Lake Team"""


def _limit_field(name: str, what: str):
    """A bounded count-limit field; default and bounds come from ``LIMIT_BOUNDS``."""
    default, lo, hi = LIMIT_BOUNDS[name]
    return Field(
        default=default,
        ge=lo,
        le=hi,
        description=(
            f"{what} Deployment-tunable count limit, reaching the "
            f"enforcing Lambda as {name.upper()}. Default {default}, bounds {lo}-{hi}."
        ),
    )


class DeploymentSection(BaseModel):
    """Deployment configuration section.

    Attributes:
        resource_prefix: Resource naming prefix (2-10 lowercase alphanumeric, e.g., "ml2").
            Used for all resource naming and SSM paths.
        environment: Environment name (1-20 lowercase alphanumeric chars)
        friendly_name: Human-readable display name surfaced in the UI (default: "Media Lake")
        ui_debounce_ms: Debounce (ms) for UI inputs that drive a server fetch (default: 300)
        poster_frame_seconds: Seconds into a video of the still shown before it plays (default: 3)
        spaces_exclude_examples: Leave example Spaces out of the UI build (default: True)
        enable_encryption: Enable encryption for resources (default: True)
        enable_versioning: Enable versioning for S3 buckets (default: True)
        enable_cloudtrail: Enable CloudTrail logging (default: True)
        max_*: Count limits — see ``config.limits``
    """

    model_config = ConfigDict(extra="forbid")

    resource_prefix: str = Field(
        ...,
        pattern=r"^[a-z][a-z0-9]{1,9}$",
        description="Resource naming prefix: 2-10 lowercase alphanumeric, starting with a letter (e.g., 'ml2')",
    )
    environment: str = Field(
        ...,
        pattern=r"^[a-z][a-z0-9]{0,19}$",
        description="1-20 lowercase alphanumeric, starting with a letter (e.g., 'dev', 'staging', 'prod')",
    )
    friendly_name: str = Field(
        default="Media Lake",
        min_length=1,
        max_length=60,
        description="Human-readable display name surfaced in the UI (e.g. '{friendly_name} Health')",
    )
    ui_debounce_ms: int = Field(
        default=300,
        ge=0,
        le=5000,
        description=(
            "Debounce in milliseconds for UI inputs that drive a server fetch (search "
            "boxes, facet text fields). 0 disables debouncing. Bounded at 5000 because a "
            "longer delay reads as a broken input rather than a deliberate one."
        ),
    )
    poster_frame_seconds: int = Field(
        default=3,
        ge=0,
        le=3600,
        description=(
            "Seconds into a video of the still frame the UI shows before it plays (cards, "
            "grids, the detail player). The frame is looked up from the asset's scrub "
            "track at display time, so changing this needs no reprocessing and applies to "
            "every asset already ingested. A video shorter than this shows its last "
            "frame; 0 shows the first frame. Whole seconds because the pipeline captures "
            "one frame per second. The pipeline's own poster.jpg is configured separately "
            "on the generate-webvtt node (poster_frame_seconds, default 3)."
        ),
    )
    spaces_exclude_examples: bool = Field(
        default=True,
        description=(
            "Leave the example Spaces (a manifest with example: true, such as the starter "
            "and the social-feed example) out of the UI build, so they are neither in the "
            "bundle nor in the launcher. True when absent; the dev environment file sets "
            "false. The CDK context key spaces_exclude_examples, if given, wins."
        ),
    )
    enable_encryption: bool = Field(default=True, description="Enable encryption")
    enable_versioning: bool = Field(default=True, description="Enable S3 versioning")
    enable_cloudtrail: bool = Field(default=True, description="Enable CloudTrail")
    alarm_email: str | None = Field(
        default=None,
        description=(
            "Optional e-mail subscribed to the platform alarm topic (Q10 A); set "
            "only from environments.<env>.alarm_email in the local deploy config."
        ),
    )
    # --- Count limits: see infra/config/limits.py ---------------
    max_review_subjects: int = _limit_field(
        "max_review_subjects", "Subjects (assets segments) one review may carry."
    )
    max_run_group_subjects: int = _limit_field(
        "max_run_group_subjects", "Subjects one run group may launch a pipeline on."
    )
    max_segment_row_fanout: int = _limit_field(
        "max_segment_row_fanout",
        "Lane rows one trigger may fan out to; the ceiling on a trigger's own cap.",
    )
    max_resolve_refs: int = _limit_field("max_resolve_refs", "Refs per POST /assets/resolve.")
    max_resolve_rows_per_lane: int = _limit_field(
        "max_resolve_rows_per_lane", "Overlapping rows POST /assets/resolve returns per lane."
    )
    max_resolve_lanes_per_ref: int = _limit_field(
        "max_resolve_lanes_per_ref", "Lanes POST /assets/resolve overlays per ref."
    )
    max_comments_per_subject: int = _limit_field(
        "max_comments_per_subject", "Comments on one subject (an asset or one segment of it)."
    )
    max_comments_per_asset: int = _limit_field(
        "max_comments_per_asset", "Comments across every subject of one asset."
    )
    lane_applying_stale_seconds: int = _limit_field(
        "lane_applying_stale_seconds",
        "Seconds a lane write may stay applying before it reads as failed and is rolled back.",
    )

    @model_validator(mode="after")
    def _opensearch_domain_name_fits(self) -> DeploymentSection:
        """Reject a prefix and environment too long for the OpenSearch domain name.

        The domain is named ``{resource_prefix}-{environment}-search`` and OpenSearch
        allows 28 characters, which leaves 20 for the prefix and environment together.
        """
        name = f"{self.resource_prefix}-{self.environment}-search"
        if len(name) > 28:
            raise ValueError(
                f"resource_prefix and environment make the OpenSearch domain name "
                f"'{name}' ({len(name)} characters); the limit is 28, so "
                f"len(resource_prefix) + len(environment) must be at most 20"
            )
        return self


class OpenSearchConfig(BaseModel):
    """OpenSearch infrastructure configuration.

    Supports both dedicated-master and collapsed (no dedicated master) topologies.
    When master_node_count is omitted or 0, the cluster runs in collapsed mode
    where data nodes also serve as master-eligible nodes.

    OpenSearch provisioning rules enforced by validation:
    - Dedicated master nodes must be 3 or 5 (odd for quorum).
    - Multi-AZ requires data_node_count >= availability_zone_count and evenly
      divisible by it.
    - Single data node forces availability_zone_count=1 (no zone awareness).
    - T2/T3 instance families do not support dedicated master nodes.

    Attributes:
        engine_version: OpenSearch engine version (default: "3.3")
        data_node_count: Number of data nodes (1-80)
        data_node_type: Instance type for data nodes
        master_node_count: Number of dedicated master nodes (0, 3, or 5). 0 = collapsed.
        master_node_type: Instance type for dedicated master nodes (required when master_node_count > 0)
        volume_size_gb: EBS volume size per data node in GB (10-16384)
        availability_zone_count: Number of AZs for zone awareness (1, 2, or 3)
    """

    model_config = ConfigDict(extra="forbid")

    engine_version: str = Field(default="3.3", description="OpenSearch engine version")
    data_node_count: int = Field(..., ge=1, le=80, description="Number of data nodes (1-80)")
    data_node_type: str = Field(
        default="t3.medium.search",
        description="Instance type for data nodes",
    )
    master_node_count: int | None = Field(
        default=None,
        description="Dedicated master node count (0/None=collapsed, 3 or 5 for dedicated)",
    )
    master_node_type: str | None = Field(
        default=None,
        description="Instance type for dedicated master nodes (required when master_node_count > 0)",
    )
    volume_size_gb: int = Field(
        ...,
        ge=10,
        le=16384,
        description="EBS volume size per data node in GB (10-16384)",
    )
    availability_zone_count: int = Field(
        default=1,
        ge=1,
        le=3,
        description="Number of AZs for zone awareness (1, 2, or 3)",
    )

    @field_validator("master_node_count")
    @classmethod
    def validate_master_node_count(cls, v: int | None) -> int | None:
        """Master node count must be 0/None (collapsed), 3, or 5."""
        if v is not None and v != 0 and v not in (3, 5):
            raise ValueError(
                f"master_node_count must be 0 (collapsed), 3, or 5 — got {v}. "
                "OpenSearch requires an odd number for quorum."
            )
        return v

    @model_validator(mode="after")
    def validate_opensearch_topology(self) -> OpenSearchConfig:
        """Enforce OpenSearch provisioning constraints across fields."""
        effective_masters = self.master_node_count or 0

        # Single data node cannot use multi-AZ
        if self.data_node_count == 1 and self.availability_zone_count > 1:
            raise ValueError(
                "A single data node cannot use multi-AZ. "
                "Set availability_zone_count=1 or increase data_node_count."
            )

        # Multi-AZ: data nodes must be evenly divisible by AZ count
        if (
            self.availability_zone_count > 1
            and self.data_node_count % self.availability_zone_count != 0
        ):
            raise ValueError(
                f"data_node_count ({self.data_node_count}) must be evenly divisible "
                f"by availability_zone_count ({self.availability_zone_count})."
            )

        # Dedicated masters require a master_node_type
        if effective_masters > 0 and not self.master_node_type:
            raise ValueError("master_node_type is required when master_node_count > 0.")

        # T2/T3 data nodes cannot have dedicated master nodes
        if effective_masters > 0 and self.data_node_type:
            family = self.data_node_type.split(".")[0].lower()
            if family in ("t2", "t3"):
                raise ValueError(
                    f"T2/T3 instance families ({self.data_node_type}) do not support "
                    "dedicated master nodes. Use a non-burstable instance type or "
                    "set master_node_count to 0."
                )

        return self


class ProvisionedConcurrencyCategories(BaseModel):
    """Provisioned concurrency per function category.

    A category left unset falls through to ``ProvisionedConcurrencyConfig.default``.

    Attributes:
        api: Every API Lambda built by ``LambdaFactory`` (the ``api``,
            ``api_parallel`` and ``api_max`` profiles).
        authorizer: The API Gateway custom authorizer.
    """

    model_config = ConfigDict(extra="forbid")

    api: int | None = Field(
        default=None,
        ge=0,
        le=100,
        description="API Lambdas (None = use the global default)",
    )
    authorizer: int | None = Field(
        default=_ApiGateway.AUTHORIZER_PROVISIONED_CONCURRENCY,
        ge=0,
        le=100,
        description=(
            "Custom authorizer, on the critical path of every request. Defaults to five "
            "warm instances (ApiGateway.AUTHORIZER_PROVISIONED_CONCURRENCY)."
        ),
    )


class ProvisionedConcurrencyConfig(BaseModel):
    """Provisioned concurrency, resolved per function in three levels.

    ``functions`` wins over ``categories``, which wins over ``default``. A function
    is keyed by its short name (``function_name`` without the resource prefix and
    environment, e.g. ``custom-authorizer``).

    Attributes:
        default: Applies to every function with no category or function value.
        categories: Per-category values.
        functions: Per-function values.
    """

    model_config = ConfigDict(extra="forbid")

    default: int = Field(default=0, ge=0, le=100, description="Global default (0 = none)")
    categories: ProvisionedConcurrencyCategories = Field(
        default_factory=lambda: ProvisionedConcurrencyCategories(),
    )
    functions: dict[str, int] = Field(
        default_factory=lambda: {
            "search-api": 1,
            "media-api": 3,
            "assets-api": 2,
            "agents-gateway-interceptor": 1,
        },
        description=(
            "Per-function overrides, keyed by short function name. The default keeps "
            "one warm search API environment (see SearchServiceStack), three media API "
            "environments (a TAMS asset page sends three segment reads at once) and two "
            "assets API environments (the asset read, the playback resolve and the media "
            "API's viewer check arrive together), and one AgentCore Gateway interceptor "
            "environment (a cold one made Claude's first load of the inline player time out)."
        ),
    )

    @field_validator("functions")
    @classmethod
    def _check_function_values(cls, value: dict[str, int]) -> dict[str, int]:
        for name, count in value.items():
            if not 0 <= count <= 100:
                raise ValueError(f"provisioned_concurrency.functions.{name} must be 0-100")
        return value

    def resolve(self, function_name: str, category: str | None = None) -> int:
        """Provisioned concurrency for one function.

        Args:
            function_name: Short function name.
            category: The function's category (a field of
                :class:`ProvisionedConcurrencyCategories`), or None.

        Returns:
            The number of provisioned executions; 0 means none.
        """
        if function_name in self.functions:
            return self.functions[function_name]
        if category is not None:
            value = getattr(self.categories, category)
            if value is not None:
                return value
        return self.default


class ReservedConcurrencyCategories(BaseModel):
    """Reserved concurrency per function category.

    Unset (None) means the category sets nothing and the next level applies.

    Attributes:
        api: Every API Lambda built by ``LambdaFactory`` (the ``api``,
            ``api_parallel`` and ``api_max`` profiles).
        authorizer: The API Gateway custom authorizer.
    """

    model_config = ConfigDict(extra="forbid")

    api: int | None = Field(default=None, ge=1, le=1000, description="API Lambdas")
    authorizer: int | None = Field(default=None, ge=1, le=1000, description="Custom authorizer")


class ReservedConcurrencyConfig(BaseModel):
    """Reserved concurrency: a global switch, then values in three levels.

    With ``enabled`` false no function reserves anything, whatever the other
    fields or the code say. Otherwise a function's reservation is the first of:

    1. ``functions[<name>]``, keyed by short function name;
    2. the reservation set in code for that function (call site or profile);
    3. ``categories.<category>``;
    4. ``default``;

    and no reservation if all are unset. A value in code is specific to one
    function, so it outranks the category and the default; only a config entry
    for that same function replaces it.

    Every reservation is carved out of the account's unreserved pool, which Lambda
    keeps at 100 or more. A ``default`` applies to every function without its own
    value, so even a small one multiplies by the number of functions.

    Attributes:
        enabled: Whether functions may reserve concurrency at all. Set to false for
            an account whose unreserved pool is already consumed from outside this
            deployment (e.g. a sandbox account whose guardrail reserves ~890 of the
            1000-unit quota). Lambda rejects any reservation that would push the
            pool below 100, so there the reservations would fail the deploy.
            Functions then scale against the shared account pool instead of a
            private slice.
        default: Applies to every function with no value at a higher level.
        categories: Per-category values.
        functions: Per-function values.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=True, description="Allow per-function reservations")
    default: int | None = Field(
        default=None, ge=1, le=1000, description="Global default (None = no reservation)"
    )
    categories: ReservedConcurrencyCategories = Field(
        default_factory=lambda: ReservedConcurrencyCategories(),
    )
    functions: dict[str, int] = Field(
        default_factory=dict,
        description="Per-function values, keyed by short function name",
    )

    @field_validator("functions")
    @classmethod
    def _check_function_values(cls, value: dict[str, int]) -> dict[str, int]:
        for name, count in value.items():
            if not 1 <= count <= 1000:
                raise ValueError(f"reserved_concurrency.functions.{name} must be 1-1000")
        return value

    def resolve(
        self, function_name: str, category: str | None = None, in_code: int | None = None
    ) -> int | None:
        """Reserved concurrency for one function.

        Args:
            function_name: Short function name.
            category: The function's category (a field of
                :class:`ReservedConcurrencyCategories`), or None.
            in_code: The reservation the function's code sets, or None.

        Returns:
            The reservation, or None for no reservation.
        """
        if not self.enabled:
            return None
        if function_name in self.functions:
            return self.functions[function_name]
        if in_code is not None:
            return in_code
        if category is not None:
            value = getattr(self.categories, category)
            if value is not None:
                return value
        return self.default


class LambdaConfig(BaseModel):
    """Lambda infrastructure configuration.

    Attributes:
        default_memory_mb: Default memory allocation in MB (128-10240)
        default_timeout_seconds: Default timeout in seconds (1-900)
        long_running_timeout_seconds: Long-running Lambda timeout (1-900)
        api_timeout_seconds: API Lambda timeout (1-900)
        background_memory_mb: Background Lambda memory in MB (128-10240)
        background_timeout_seconds: Background Lambda timeout (1-900)
        log_level: Powertools log level (default: INFO)
        log_retention_days: CloudWatch log retention in days (default: 30)
        debug_mode: Enable debug/dev mode for Powertools (default: False)
        enable_tracing: Enable X-Ray tracing (default: True)
        metrics_namespace: CloudWatch metrics namespace (default: MediaLake)
        snap_start: Enable SnapStart for Python Lambdas (default: True)
        provisioned_concurrency: Provisioned concurrency hierarchy
        reserved_concurrency: Reserved concurrency settings
    """

    model_config = ConfigDict(extra="forbid")

    default_memory_mb: int = Field(
        ...,
        ge=128,
        le=10240,
        description="Default memory in MB (128-10240)",
    )
    default_timeout_seconds: int = Field(
        ...,
        ge=1,
        le=900,
        description="Default timeout in seconds (1-900)",
    )
    long_running_timeout_seconds: int = Field(
        ...,
        ge=1,
        le=900,
        description="Long-running timeout in seconds (1-900)",
    )
    api_timeout_seconds: int = Field(
        ...,
        ge=1,
        le=900,
        description="API timeout in seconds (1-900)",
    )
    background_memory_mb: int = Field(
        ...,
        ge=128,
        le=10240,
        description="Background memory in MB (128-10240)",
    )
    background_timeout_seconds: int = Field(
        ...,
        ge=1,
        le=900,
        description="Background timeout in seconds (1-900)",
    )
    log_level: str = Field(
        default="INFO",
        description="Powertools log level (DEBUG, INFO, WARNING, ERROR)",
    )
    log_retention_days: int = Field(
        default=30,
        ge=1,
        le=2555,
        description="CloudWatch log retention in days (1-2555)",
    )
    debug_mode: bool = Field(
        default=False,
        description="Enable debug/dev mode for Powertools",
    )
    enable_tracing: bool = Field(
        default=True,
        description="Enable X-Ray tracing",
    )
    metrics_namespace: str = Field(
        default="MediaLake",
        min_length=1,
        description="CloudWatch metrics namespace",
    )
    snap_start: bool = Field(
        default=True,
        description="Enable SnapStart for Python API Lambdas (reduces cold starts)",
    )
    provisioned_concurrency: ProvisionedConcurrencyConfig = Field(
        default_factory=lambda: ProvisionedConcurrencyConfig(),
        description="Provisioned concurrency: global default, per category, per function",
    )
    reserved_concurrency: ReservedConcurrencyConfig = Field(
        default_factory=lambda: ReservedConcurrencyConfig(),
        description="Reserved concurrency settings",
    )


class CloudFrontConfig(BaseModel):
    """CloudFront infrastructure configuration.

    Attributes:
        price_class: CloudFront price class (e.g., "PriceClass_100")
        default_ttl_seconds: Default TTL in seconds
        min_ttl_seconds: Minimum TTL in seconds
        max_ttl_seconds: Maximum TTL in seconds
    """

    model_config = ConfigDict(extra="forbid")

    price_class: str = Field(
        ...,
        pattern=r"^PriceClass_(100|200|All)$",
        description="CloudFront price class (PriceClass_100 | PriceClass_200 | PriceClass_All)",
    )
    default_ttl_seconds: int = Field(..., ge=0, description="Default TTL in seconds")
    min_ttl_seconds: int = Field(..., ge=0, description="Minimum TTL in seconds")
    max_ttl_seconds: int = Field(..., ge=0, description="Maximum TTL in seconds")

    @model_validator(mode="after")
    def validate_ttl_order(self) -> CloudFrontConfig:
        """CloudFront rejects a cache policy unless min <= default <= max."""
        if not self.min_ttl_seconds <= self.default_ttl_seconds <= self.max_ttl_seconds:
            raise ValueError(
                "infrastructure.cloudfront TTLs must satisfy min_ttl_seconds <= "
                "default_ttl_seconds <= max_ttl_seconds"
            )
        return self


class S3Config(BaseModel):
    """S3 infrastructure configuration.

    Attributes:
        default_expiration_days: Default object expiration in days
        logs_expiration_days: Logs expiration in days
        working_artifact_expiration_days: Days a working artifact survives —
            pipeline execution data and generated media not yet saved as an asset.
            Shared so the two cannot drift, and overridable per environment.
    """

    model_config = ConfigDict(extra="forbid")

    default_expiration_days: int = Field(..., ge=0, description="Default expiration in days")
    logs_expiration_days: int = Field(..., ge=0, description="Logs expiration in days")
    working_artifact_expiration_days: int = Field(
        90,
        ge=1,
        description="Days a working artifact survives (pipeline data, generated media)",
    )


class DynamoDBConfig(BaseModel):
    """DynamoDB infrastructure configuration.

    Attributes:
        pitr_max_recovery_days: Max days for point-in-time recovery (1-35)
        enable_encryption: Enable encryption at rest
        encryption_type: Encryption type (AWS_MANAGED, DYNAMO_OWNED, CUSTOMER_MANAGED)
    """

    model_config = ConfigDict(extra="forbid")

    pitr_max_recovery_days: int = Field(
        default=30,
        ge=1,
        le=35,
        description="Max PITR recovery days (1-35)",
    )
    enable_encryption: bool = Field(default=True, description="Enable encryption at rest")
    encryption_type: str = Field(
        default="AWS_MANAGED",
        pattern=r"^(AWS_MANAGED|DYNAMO_OWNED|CUSTOMER_MANAGED)$",
        description="Encryption type",
    )


class InfrastructureSection(BaseModel):
    """Infrastructure configuration section.

    Contains all infrastructure-related configurations including
    OpenSearch, Lambda, CloudFront, S3, and DynamoDB settings.

    Attributes:
        opensearch: OpenSearch configuration
        lambda_config: Lambda configuration (aliased as "lambda" in JSON)
        cloudfront: CloudFront configuration
        s3: S3 configuration
        dynamodb: DynamoDB configuration
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    opensearch: OpenSearchConfig
    lambda_config: LambdaConfig = Field(alias="lambda")
    cloudfront: CloudFrontConfig
    s3: S3Config
    dynamodb: DynamoDBConfig


class AuditSection(BaseModel):
    """Audit configuration section.

    Controls retention periods for various audit logs.

    Retention tiers provide layered defaults:
    - infra_retention_days: default for all infrastructure logs (VPC flow, etc.)
    - vpc_flow_log_retention_days: specific override for VPC flow logs

    Resolution order for VPC flow logs:
      vpc_flow_log_retention_days → infra_retention_days → CloudWatch.DEFAULT_INFRA_RETENTION_DAYS

    Attributes:
        cloudtrail_retention_days: CloudTrail log retention (0-2555 days, 0=infinite)
        cloudwatch_logs_retention_days: CloudWatch log retention (0-2555 days)
        s3_access_logs_retention_days: S3 access log retention (0-2555 days)
        infra_retention_days: Default retention for infrastructure logs (0-2555 days, optional)
        vpc_flow_log_retention_days: VPC flow log retention override (0-2555 days, optional)
    """

    model_config = ConfigDict(extra="forbid")

    cloudtrail_retention_days: int = Field(
        ...,
        ge=0,
        le=2555,
        description="CloudTrail retention (0-2555 days)",
    )
    cloudwatch_logs_retention_days: int = Field(
        ...,
        ge=0,
        le=2555,
        description="CloudWatch retention (0-2555 days)",
    )
    s3_access_logs_retention_days: int = Field(
        ...,
        ge=0,
        le=2555,
        description="S3 access log retention (0-2555 days)",
    )
    infra_retention_days: int | None = Field(
        default=None,
        ge=0,
        le=2555,
        description="Default retention for infrastructure logs (0-2555 days)",
    )
    vpc_flow_log_retention_days: int | None = Field(
        default=None,
        ge=0,
        le=2555,
        description="VPC flow log retention override (0-2555 days)",
    )

    # --- Media Lake audit trail (the audit service) --------------------------
    # How long the platform's own audit trail is kept is a compliance choice per
    # deployment. Defaults are today's lifetimes.
    record_retention_days: int = Field(
        default=_OpenSearch.AUDIT_RECORD_DEFAULT_RETENTION_DAYS,
        ge=1,
        description="Days an audit record is kept in DynamoDB before its TTL removes it.",
    )
    index_hot_days: int = Field(
        default=_OpenSearch.ACTIVITY_EVENTS_DEFAULT_HOT_DAYS,
        ge=1,
        description="Days a searchable activity-events index stays writable before it rolls over.",
    )
    index_retention_days: int = Field(
        default=_OpenSearch.ACTIVITY_EVENTS_DEFAULT_TOTAL_DAYS,
        ge=2,
        description=(
            "Index age at which a searchable activity-events index is deleted. Applies from "
            "the next index rollover (ISM snapshots its policy onto an index)."
        ),
    )
    tenant_deletion: Literal["erase", "retain"] = Field(
        default="erase",
        description="On tenant deletion: erase the tenant's audit trail, or retain it.",
    )

    @model_validator(mode="after")
    def _index_deletion_must_outlast_rollover(self) -> AuditSection:
        if self.index_retention_days <= self.index_hot_days:
            raise ValueError(
                f"audit.index_retention_days ({self.index_retention_days}) must exceed "
                f"index_hot_days ({self.index_hot_days}): an index deleted before it rolls "
                "over is the live write index"
            )
        return self


class PipelineConfig(BaseModel):
    """Individual pipeline configuration.

    Attributes:
        batch_size: Number of items per batch (min 1)
        parallelism: Number of parallel workers (min 1)
        timeout_seconds: Pipeline timeout in seconds (min 1)
    """

    model_config = ConfigDict(extra="forbid")

    batch_size: int = Field(..., ge=1, description="Items per batch (min 1)")
    parallelism: int = Field(..., ge=1, description="Parallel workers (min 1)")
    timeout_seconds: int = Field(..., ge=1, description="Timeout in seconds (min 1)")


#: Retention periods CloudWatch Logs accepts on ``PutRetentionPolicy``. Any
#: other number is rejected at the API, so validating here turns a deploy-time
#: ``InvalidParameterException`` into a synth-time config error.
CLOUDWATCH_RETENTION_DAYS: tuple[int, ...] = (
    1,
    3,
    5,
    7,
    14,
    30,
    60,
    90,
    120,
    150,
    180,
    365,
    400,
    545,
    731,
    1096,
    1827,
    2192,
    2557,
    2922,
    3288,
    3653,
)


class PipelinesSection(BaseModel):
    """Pipelines configuration section.

    Contains configurations for all data processing pipelines.

    Attributes:
        ingestion: Ingestion pipeline configuration
        processing: Processing pipeline configuration
        step_log_retention_days: Retention for per-pipeline node/trigger Lambda
            log groups. One value drives two things so they cannot drift: the
            provisioner applies it to each node log group, and the step-logs API
            reports it so an aged-out step reads as "logs expired" rather than
            as a step that produced no output. ``0`` means never expire.
        sfn_logging_enabled: Whether each pipeline's state machine writes its
            execution history to a per-pipeline vended CloudWatch log group
            subscribed by the step-lifecycle ingest. This is the one part of
            provisioning that can fail ``CreateStateMachine`` itself, so it is a
            deployment-config switch rather than a hardcoded constant: turning it
            off restores the previous deploy path exactly. When off, step
            lifecycle still lands via ``execution_event_processor`` on
            execution-status change — freshness degrades, data does not.
    """

    model_config = ConfigDict(extra="forbid")

    ingestion: PipelineConfig
    processing: PipelineConfig
    step_log_retention_days: int = Field(
        default=30,
        description=(
            "Retention (days) for pipeline node/trigger Lambda log groups; "
            "0 = never expire. Must be a CloudWatch-accepted value."
        ),
    )
    sfn_logging_enabled: bool = Field(
        default=True,
        description=(
            "Enable Step Functions execution logging to a per-pipeline vended "
            "CloudWatch log group. Powers per-step lifecycle ingest. Set false "
            "to restore the pre-logging deploy path without a code rollback."
        ),
    )

    @field_validator("step_log_retention_days")
    @classmethod
    def _validate_retention(cls, value: int) -> int:
        """Reject retentions CloudWatch would refuse at deploy time."""
        if value == 0 or value in CLOUDWATCH_RETENTION_DAYS:
            return value
        raise ValueError(
            f"step_log_retention_days={value} is not a CloudWatch retention "
            f"value. Use 0 (never expire) or one of "
            f"{', '.join(str(day) for day in CLOUDWATCH_RETENTION_DAYS)}."
        )


class IntegrationsSection(BaseModel):
    """Integration Service configuration section.

    Attributes:
        cmk_arn: OPTIONAL customer-managed KMS key ARN used to encrypt integration
            credential secrets in Secrets Manager. Empty (the default) means the
            AWS-managed ``aws/secretsmanager`` key is used, so a deployment that
            supplies no key still works. When set, every Integration Service
            component that creates, rotates, or reads a credential is granted use
            of the key (narrowed by ``kms:ViaService`` to Secrets Manager); the
            key's own policy must also permit this account's roles to use it, or
            credential storage will fail closed.
    """

    model_config = ConfigDict(extra="forbid")

    cmk_arn: str = Field(
        default="",
        description=(
            "Optional customer-managed KMS key ARN for integration credential "
            "secrets. Empty = AWS-managed key."
        ),
    )

    @field_validator("cmk_arn")
    @classmethod
    def validate_cmk_arn(cls, v: str) -> str:
        """Apply the same key-ARN rule as the deploy-config layer.

        The merged config also carries values from ``base-config.json`` and the
        per-environment JSON, which never pass through ``EnvironmentConfig`` — so
        without this a bad ARN from those layers reached CDK unchecked.
        """
        from .yaml_models import _validate_kms_key_arn

        return _validate_kms_key_arn(v, "integrations.cmk_arn") or ""


class AgentConfig(BaseModel):
    """Individual agent configuration.

    Attributes:
        model_version: AI model version (required, min 1 char)
        confidence_threshold: Confidence threshold (0-1, optional)
        timeout_seconds: Agent timeout in seconds (min 1, optional)
    """

    model_config = ConfigDict(extra="forbid")

    model_version: str = Field(..., min_length=1, description="AI model version")
    confidence_threshold: float | None = Field(
        None,
        ge=0,
        le=1,
        description="Confidence threshold (0-1)",
    )
    timeout_seconds: int | None = Field(
        None,
        ge=1,
        description="Timeout in seconds (min 1)",
    )


class AgentsSection(BaseModel):
    """Agents configuration section.

    Contains configurations for all AI agents.

    Attributes:
        metadata_extraction: Metadata extraction agent configuration
        analysis: Analysis agent configuration
        interface_agent_model_id: Bedrock model id (or inference profile id)
            used by the interface agent runtime. Unset = the bare id of
            ``default_claude_model``. A bare id is resolved per Region to the
            in-Region id or geographic profile that serves it; a prefixed id
            (``eu.…``, ``global.…``) is a pin.
        default_claude_model: Default Claude model by name (``sonnet-5.5``,
            ``sonnet-5``, ``opus-5.5``, ``haiku``).
        bedrock_geography: Inference-profile geography override; unset =
            derived from the deployment Region.
        entity_view_model_alias: Models-service alias the entity-view wizard's AI
            generation invokes. Empty = the AI path is not offered.
    """

    model_config = ConfigDict(extra="forbid")
    metadata_extraction: AgentConfig
    analysis: AgentConfig
    interface_agent_model_id: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "Bedrock model id / inference profile id for the interface agent. Unset = "
            "the bare id of default_claude_model, resolved per Region"
        ),
    )
    default_claude_model: ClaudeModelName = Field(
        default="sonnet-5.5",
        description="Default Claude model by name, resolved per Region",
    )
    bedrock_geography: BedrockGeography | None = Field(
        default=None,
        description="Inference-profile geography override; unset = derived from the Region",
    )
    entity_view_model_alias: str = Field(
        default="",
        description=(
            "Models-service ALIAS the entity-view wizard's AI generation invokes. "
            "EMPTY by default and empty means the AI path is not offered: "
            "the wizard hides it and a direct POST to the generate route returns the "
            "deterministic draft with outcome 'model-unavailable'. Deliberately no "
            "default alias — shipping one would spend a tenant's model budget on a "
            "choice no operator made. Must match the models service's alias id shape "
            "(lowercase letters, digits and hyphens, 1-64 chars)."
        ),
    )
    # Agent Fabric deploy-time keys. They
    # take effect at deploy time only.
    run_retention_days: int = Field(
        default=90,
        ge=1,
        description=(
            "Days a run's content and records stay hot before the run archiver "
            "moves them (RUN_RETENTION_DAYS). At most session_retention_days."
        ),
    )
    session_retention_days: int = Field(
        default=90,
        ge=7,
        le=365,
        description=(
            "Days a chat and its AgentCore Memory events are kept (SESSION_RETENTION_DAYS "
            "and the Memory expiration_duration). 7 to 365."
        ),
    )
    record_run_content: bool = Field(
        default=True,
        description=(
            "Record prompts, tool arguments and results in the run store "
            "(RECORD_RUN_CONTENT). Read at call time."
        ),
    )
    runtime_tracing_enabled: bool = Field(
        default=True,
        description=(
            "tracing_enabled on the agent runtimes. When true the deploy "
            "ensures CloudWatch Transaction Search for the account and Region."
        ),
    )
    live_check_fixtures_enabled: bool = Field(
        default=False,
        description=(
            "Build the dev-only live-check fixture functions, key secret and OAuth "
            "client. Set only from the local deploy config's per-environment "
            "agents_live_check_fixtures_enabled; no committed file sets it."
        ),
    )

    @model_validator(mode="after")
    def _run_retention_within_session_retention(self) -> AgentsSection:
        """A run outliving its chat would keep content the chat no longer shows."""
        if self.run_retention_days > self.session_retention_days:
            raise ValueError(
                "agents.run_retention_days "
                f"({self.run_retention_days}) must be <= agents.session_retention_days "
                f"({self.session_retention_days})"
            )
        return self


class CognitoEmailTemplate(BaseModel):
    """Cognito email template configuration.

    Configures the invitation email sent to new users created via AdminCreateUser.
    Supports placeholders: {username} for email, {####} for temporary password.

    Attributes:
        invitation_subject: Subject line for invitation emails (max 140 chars per Cognito limit)
        invitation_body: Body template with placeholders (max 20000 chars per Cognito limit)
    """

    model_config = ConfigDict(extra="forbid")

    invitation_subject: str = Field(
        default=DEFAULT_INVITATION_SUBJECT,
        min_length=1,
        max_length=140,
        description="Email subject line (max 140 chars)",
    )
    invitation_body: str = Field(
        default=DEFAULT_INVITATION_BODY,
        min_length=1,
        max_length=20000,
        description="Email body with {username} and {####} placeholders",
    )

    @field_validator("invitation_body")
    @classmethod
    def validate_placeholders(cls, v: str) -> str:
        """Validate that required placeholders are present.

        Args:
            v: Email body string to validate

        Returns:
            Validated email body string

        Raises:
            ValueError: If {####} placeholder is missing
        """
        if "{####}" not in v:
            raise ValueError(
                "invitation_body must contain {####} placeholder for temporary password"
            )
        return v


class BatchGpuConfig(BaseModel):
    """AWS Batch GPU node compute (the ``aws_batch`` pipeline-node execution tier).

    Off by default: it stands up a managed EC2 compute environment of GPU
    instances that scales from zero, so an idle deployment pays nothing for
    the environment itself — but a running job is a GPU instance-hour, and the
    RED RAW pipeline that uses it also needs a bring-your-own REDline
    installer, so a deployment opts in deliberately.

    Attributes:
        enabled: Deploy the compute environment, job queue and dispatcher
            wiring. When false, ``aws_batch`` nodes cannot be provisioned (the
            deploy worker refuses them with a clear error).
        instance_types: EC2 GPU instance types Batch may launch, in preference
            order. All are x86_64 with one NVIDIA GPU by default; REDline's
            CUDA decode uses a single GPU.
        max_vcpus: Ceiling on concurrently running vCPUs across the
            environment — the concurrency/cost brake.
        spot: Use Spot capacity (SPOT_PRICE_CAPACITY_OPTIMIZED). A REDline job
            is interruptible in the sense that the Step Functions state retries
            it from scratch; long clips on Spot trade cost for retry risk.
        root_volume_gib: Root EBS volume per instance. The node stages the
            whole RED clip plus its ProRes output on the container's writable
            layer, which lives on this volume — size it to the longest take.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=False, description="Deploy the AWS Batch GPU node tier")
    instance_types: list[str] = Field(
        default_factory=lambda: ["g6.2xlarge", "g5.2xlarge", "g4dn.2xlarge"],
        description="EC2 GPU instance types Batch may launch (x86_64, NVIDIA)",
    )
    max_vcpus: int = Field(default=64, ge=4, le=4096, description="Environment-wide vCPU ceiling")
    spot: bool = Field(default=False, description="Use Spot capacity for the compute environment")
    root_volume_gib: int = Field(
        default=500, ge=100, le=16000, description="Root EBS GiB per instance (clip staging disk)"
    )

    @model_validator(mode="after")
    def _validate_instances(self) -> BatchGpuConfig:
        if self.enabled and not self.instance_types:
            raise ValueError(
                "batch_gpu.instance_types must list at least one GPU instance type when "
                "batch_gpu.enabled is true."
            )
        bad = [t for t in self.instance_types if not t or "." not in t]
        if bad:
            raise ValueError(f"batch_gpu.instance_types entries look malformed: {bad}")
        return self


class OnnxConfig(BaseModel):
    """ONNX feature flag.

    Gates the features that use ONNX embedding models (shot embedding and the
    identity features that read it). The models themselves are runtime models,
    installed after deploy through the runtime API (runtime-models-huggingface), so no model list lives here.

    Attributes:
        enabled: Whether the ONNX-backed features are offered.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=True, description="Offer the ONNX-backed features")


class ShotsConfig(BaseModel):
    """Shot-detection configuration.

    Separate from ``faces`` because shots are useful to a deployment that never
    runs face recognition at all — the lane is a general structural signal.

    Attributes:
        enabled: Whether the ``shot-*`` nodes, the ``shots`` lane schema, and the
            shot pipeline are deployed. When false the face pipeline falls back to
            its built-in dHash cut detection, which is the shipped default anyway,
            so turning this off degrades the probe plan rather than breaking it.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=True, description="Deploy shot detection")


class IntentRouterConfig(BaseModel):
    """Search intent-router configuration.

    The router itself is a runtime model (the package with
    ``platformBinding: search-intent-router``), installed after deploy through the
    runtime API; this block only says
    how Search uses it once it is there.

    Attributes:
        consult_on_query: Whether the search API asks the router to weight a query.
            False leaves an installed router unreferenced by the query path, which is
            the state a shadow evaluation runs in: the router is invocable and
            scoreable without any user seeing its ordering.
        capture_channel_ranks: Whether the search plan carries each fusing channel's
            ranked keys. This is what makes an offline evaluation possible at all: the
            per-channel ordering exists only transiently inside fusion, so without
            capture a recorded run cannot be assembled from the response, the cached
            result set, or a replay. Deliberately independent of the router switches —
            it records the fusion INPUT and is just as useful for tuning static profile
            weights. Off by default: it widens what a response discloses (retrieval
            depth and per-channel order, though only over documents the caller could
            already retrieve, since the keys come from hits already tenant- and
            lifecycle-filtered at the OpenSearch query).
        budget_ms: How long the query path will wait for the router before giving up and
            fusing with the profile's static weights. Measured on real hardware,
            generation takes 3.4–6.5 s on a warm arm64 function at 2 vCPU, so the
            default is 8000 ms — above the measured maximum, because a budget that
            abandons every call makes ``consult_on_query`` a no-op. Only a cache MISS
            pays it; a repeat is served from the answer cache in single-digit ms.
    """

    model_config = ConfigDict(extra="forbid")

    consult_on_query: bool = Field(
        default=False,
        description="Let the search API weight queries with the router",
    )
    capture_channel_ranks: bool = Field(
        default=False,
        description="Have the search plan carry each fusing channel's ranked keys",
    )
    budget_ms: int = Field(
        default=8000,
        gt=0,
        description="Wall-clock budget for the routing stage, in milliseconds",
    )


#: A driver id as the runtime driver registry writes it (``driver_registry._SLUG``).
_DRIVER_SLUG = r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$"


def _unique_slugs(field: str, values: list[str]) -> list[str]:
    duplicates = sorted({v for v in values if values.count(v) > 1})
    if duplicates:
        raise ValueError(f"{field} contains duplicate entries: {duplicates}")
    return values


class ModelRuntimeResidency(BaseModel):
    """``models.runtime.home_location.residency``: what the home location attests.

    Written verbatim into the ``LOCATION#home`` record and matched by
    placement against a model's residency requirements. Both lists are free-form
    labels the operator owns (``["eu"]``, ``["gdpr"]``); empty means the home
    location claims nothing.
    """

    model_config = ConfigDict(extra="forbid")

    jurisdictions: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)

    @field_validator("jurisdictions", "tags")
    @classmethod
    def _non_empty_unique(cls, values: list[str], info) -> list[str]:
        for value in values:
            if not value or value != value.strip():
                raise ValueError(
                    f"models.runtime.home_location.residency.{info.field_name} entries must "
                    f"be non-empty and unpadded, got {value!r}"
                )
        return _unique_slugs(f"models.runtime.home_location.residency.{info.field_name}", values)


class ModelRuntimeHomeLocation(BaseModel):
    """``models.runtime.home_location``: facts about the deployment's own location."""

    model_config = ConfigDict(extra="forbid")

    residency: ModelRuntimeResidency = Field(default_factory=ModelRuntimeResidency)


class ModelRuntimeLocations(BaseModel):
    """``models.runtime.locations``: where home's location manager may go.

    The location manager's identity policy allows assuming a model location role only in these
    accounts, or in the Organization when ``organization_id`` is set. Home's own account is listed
    too when it hosts a location in another region. Empty means no location can be reached.
    """

    model_config = ConfigDict(extra="forbid")

    accounts: list[str] = Field(default_factory=list)
    organization_id: str | None = Field(default=None, pattern=r"^o-[a-z0-9]{10,32}$")

    @field_validator("accounts")
    @classmethod
    def _account_ids(cls, values: list[str]) -> list[str]:
        for value in values:
            if not re.fullmatch(r"\d{12}", value):
                raise ValueError(
                    f"models.runtime.locations.accounts entries are 12 digits: {value!r}"
                )
        return _unique_slugs("models.runtime.locations.accounts", values)


class ModelRuntimeConfig(BaseModel):
    """``models.runtime``: the runtime-model control plane.

    Attributes:
        experimental_drivers: Registry driver ids an ``experimental`` driver may be
            installed under in THIS deployment. Shape only here —
            slugs, no duplicates. Two rules deliberately live elsewhere: membership in
            the registry is checked where the registry is loaded, and "never in
            production" is enforced by ``ModelRuntimeStack`` (it drops the list for a
            production environment) rather than here, because one config file may be
            shared by nonprod and production deployments.
        home_location: What the home location record attests (residency).
    """

    model_config = ConfigDict(extra="forbid")

    experimental_drivers: list[str] = Field(
        default_factory=list,
        description="Experimental runtime drivers enabled in this nonprod deployment",
    )
    home_location: ModelRuntimeHomeLocation = Field(default_factory=ModelRuntimeHomeLocation)
    locations: ModelRuntimeLocations = Field(default_factory=ModelRuntimeLocations)

    @field_validator("experimental_drivers")
    @classmethod
    def _driver_slugs(cls, values: list[str]) -> list[str]:
        for value in values:
            if not isinstance(value, str) or not re.match(_DRIVER_SLUG, value):
                raise ValueError(
                    f"models.runtime.experimental_drivers entries must be driver ids "
                    f"matching {_DRIVER_SLUG}, got {value!r}"
                )
        return _unique_slugs("models.runtime.experimental_drivers", values)


class HuggingFaceConfig(BaseModel):
    """``models.huggingface``: Hub import (runtime-models-huggingface).

    Attributes:
        admin_import: Let a platform administrator import a Hub repository that is not in
            the reviewed catalog, by repository, commit and profile. Off by default. Such a
            model is ``unreviewed`` and passes the same vetting as a catalog entry.
    """

    model_config = ConfigDict(extra="forbid")

    admin_import: bool = Field(
        default=False, description="Allow importing Hub models outside the reviewed catalog"
    )


class ModelsConfig(BaseModel):
    """``models``: the models domain: the runtime control plane and Hub import."""

    model_config = ConfigDict(extra="forbid")

    runtime: ModelRuntimeConfig = Field(default_factory=ModelRuntimeConfig)
    huggingface: HuggingFaceConfig = Field(default_factory=HuggingFaceConfig)


class FacesConfig(BaseModel):
    """Face-recognition configuration.

    Six independent decisions, not one switch, because they are made by different
    people for different reasons: whether the feature exists at all, whether it
    reads a persistent biometric collection, whether it STORES vectors in one,
    whether a machine may name a person unattended, whether a high-confidence
    match writes straight through, and whether a public-figure API is called.

    ``suggestion_enabled``, ``enrollment_enabled`` and ``unattended_identities``
    all default to **true** — the feature is **opt-out**.

    That reverses the original posture, deliberately. Opt-in did not survive
    contact with the product: the shipped ``person-identity-pipeline`` template
    only deploys its ``face-resolve`` step when all three are on, and the pipeline
    deploy validator rejects the pipeline otherwise — so the default configuration
    could not run the feature it shipped, and every deployment that wanted it had to
    find three flags first. A default nobody can use is not a safe default, it is a
    broken one.

    **What inheriting these defaults means, stated plainly.** The deployment stores
    face vectors in a persistent per-tenant collection and lets a machine name
    people with no human review. An environment that must not do that has to say so.

    **Opting out takes more than one line, and that is a real cost of this
    reversal.** The validator below still refuses an incoherent combination rather
    than quietly repairing it, and with the gating flags now inherited as ``true``
    the obvious one-liners FAIL at synth:

    - ``faces.enabled: false`` alone → refused; the three dependents are still
      inherited ``true``, which describes a deployment that does not exist.
    - ``faces.enrollment_enabled: false`` alone → refused; inherited
      ``unattended_identities: true`` requires it.

    So the opt-out is the explicit form, and the error message names the missing
    flags when it is not::

        "faces": {
          "suggestion_enabled": false,
          "enrollment_enabled": false,
          "unattended_identities": false
        }

    ``prod`` and ``euw`` both carry exactly that. Making the single-line form work
    would mean cascading a false gate down its dependents at MERGE time, which is a
    separate decision: it would also silence the three genuinely-wrong combinations
    the validator exists to catch.

    **Consent and legal basis still live here and nowhere else**, and the reversal
    makes that MORE load-bearing rather than less: the decision is no longer
    recorded by the act of switching storage on, so for an inheriting environment
    the accountable decision is the choice not to opt out. A per-decision
    ``consent_basis`` field was deliberately dropped and stays dropped: a reviewer
    working a triage queue is not the person who determines a lawful basis, and
    asking them to assert one per face produces a field full of defaults that reads
    like consent was captured when it was not.

    Attributes:
        enabled: Whether the feature exists. When false the face nodes are not
            deployed, the package is not seeded, and no face schema is seeded —
            absent, not merely idle.
        suggestion_enabled: Whether ``face-suggest`` is deployed and a persistent
            collection is ever READ. When false, appearance pipelines run
            untouched.
        auto_accept_matches: Whether a match at or above the auto-accept floor
            writes ``personId`` directly. When false every collection match
            becomes a pre-filled ``identity.naming`` review instead.
        enrollment_enabled: **The one place face-vector storage is decided**, and
            now the one line an environment sets to opt out of the whole path. When
            false no tenant collection is provisioned and the face-attach route does
            not exist, so no vector ever persists. Naming still works; the identity
            simply has no vector and cannot be matched by a later run.
        unattended_identities: Whether a pipeline may mint or name identities
            without a review. When false, ``review_mode`` values other than
            ``required`` are rejected at pipeline deploy, ``face-resolve`` is not
            deployed, and the transition routes refuse a ``policyRef``.
        celebrity_naming_enabled: Whether ``RecognizeCelebrities`` is called.
            When false ``nameSource: celebrity_vote`` never occurs.
        voice_enrollment_enabled: Whether voiceprints may be stored as ``voice``
            evidence (``VOICES_ENROLLMENT_ENABLED``).
            Default false. While false, ``POST /entities/{id}/evidence`` refuses voice
            and no tenant's ``identity.voiceprints`` can be ``persistent``.
        run_artifact_ttl_days: How long a run's artifact prefix survives past run
            completion. This is the **only** retention clock for
            pre-identity evidence — detections, crops, candidate records — and it
            is deliberately not the runtime-data bucket's 90-day lifecycle: the
            prefix holds face crops, so an unbounded lifetime there is a privacy
            liability rather than a storage bill. Lower it and reviews that
            outlive the window lose their evidence (review creation COPIES the
            candidate record for exactly this reason); raise it and biometric
            derivatives sit around longer than the work that needed them.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=True, description="Deploy the face-recognition feature")
    suggestion_enabled: bool = Field(
        default=True, description="Deploy face-suggest and read the persistent collection"
    )
    auto_accept_matches: bool = Field(
        default=True, description="Write personId directly on a high-confidence match"
    )
    enrollment_enabled: bool = Field(
        default=True, description="Store face vectors in a persistent tenant collection"
    )
    unattended_identities: bool = Field(
        default=True, description="Allow a pipeline to name identities with no human review"
    )
    celebrity_naming_enabled: bool = Field(
        default=True, description="Call RecognizeCelebrities for public-figure naming"
    )
    voice_enrollment_enabled: bool = Field(
        default=False,
        description=(
            "Store voiceprints as voice evidence (VOICES_ENROLLMENT_ENABLED). Off by "
            "default: biometric storage is opted into. It also caps every tenant's "
            "identity.voiceprints switch below `persistent`."
        ),
    )
    run_artifact_ttl_days: int = Field(
        default=30,
        ge=1,
        le=365,
        description="Days a run's artifact prefix survives past run completion",
    )

    @model_validator(mode="after")
    def _validate_flag_dependencies(self) -> FacesConfig:
        """Refuse the flag combinations that would deploy something incoherent.

        Each of these fails **at synth**, loudly, rather than deploying a stack
        whose components cannot do what the configuration claims:

        - ``suggestion_enabled`` / ``enrollment_enabled`` /
          ``unattended_identities`` require ``enabled``: with the feature absent
          there is nothing for them to modify, and a config that reads as
          "suggestion on" while no face node exists is worse than one that fails.

          ``auto_accept_matches`` and ``celebrity_naming_enabled`` are deliberately
          NOT in that list even though they read like siblings. Both default to
          ``true``, so constraining them would reject every disabled-feature config
          that simply left the defaults alone; and on a disabled feature they decide
          nothing, so the rule would only make an operator edit a line that changes
          no behaviour. Pinned by
          ``test_auto_accept_is_not_forced_off_when_the_feature_is_off``.
        - ``enrollment_enabled`` requires ``suggestion_enabled``: a stored vector
          is only useful to something that searches for it. Storing biometrics
          nothing reads is the one outcome with cost and risk but no benefit.
        - ``unattended_identities`` requires **both**. Match-before-mint is what
          stops one person becoming one identity per asset, and the only
          cross-asset lookup in this design is a search against the tenant
          collection — which holds vectors only if something stored them. So
          unattended naming with enrollment off means every asset searches an
          empty collection, matches nothing, and mints fresh: tens of thousands of
          unlinked drafts across a modest library, each projected to OpenSearch
          and Neptune and each proposing merges. Hiding drafts from browse makes
          that invisible, not harmless.

        Note what is NOT forced: nothing is repaired. With the gating flags now
        inherited as ``true`` (the feature is opt-out), a partial opt-out such as
        ``enabled: false`` or ``enrollment_enabled: false`` on its own lands in one
        of the rules above and is refused. That is the documented cost of refusing
        rather than coercing — see the class docstring for the explicit opt-out
        form, which is what ``prod`` and ``euw`` carry.
        """
        if not self.enabled:
            dependent = [
                name
                for name in ("suggestion_enabled", "enrollment_enabled", "unattended_identities")
                if getattr(self, name)
            ]
            if dependent:
                raise ValueError(
                    f"faces.{{{', '.join(dependent)}}} require faces.enabled=true — "
                    "with the feature absent there is nothing for them to modify"
                )
            return self

        if self.enrollment_enabled and not self.suggestion_enabled:
            raise ValueError(
                "faces.enrollment_enabled requires faces.suggestion_enabled=true — a stored "
                "face vector is only useful to something that searches for it, so storing "
                "biometrics nothing reads carries the cost and the risk with no benefit"
            )

        if self.unattended_identities and not (self.suggestion_enabled and self.enrollment_enabled):
            missing = [
                name
                for name in ("suggestion_enabled", "enrollment_enabled")
                if not getattr(self, name)
            ]
            raise ValueError(
                f"faces.unattended_identities requires faces.{{{', '.join(missing)}}}=true. "
                "Match-before-mint is what stops one person becoming one identity per asset, "
                "and its only cross-asset lookup is a search against the tenant collection — "
                "which holds vectors only if enrollment stored them. Unattended naming "
                "against an empty collection matches nothing and mints a fresh draft per "
                "asset, at 15-40 clusters per content hour"
            )
        return self

    @classmethod
    def withheld(cls) -> FacesConfig:
        """The posture a MISSED WIRING must fall to — capability withheld.

        A different question from the default, and the distinction is load-bearing.
        The default answers "what does a deployment get when its config says
        nothing?" and is now permissive: the feature is opt-out. This answers "what
        does a stack get when a developer forgets to pass the config through?" and
        must stay restrictive, because that is a bug rather than a decision, and a
        bug must not silently grant biometric storage or unattended naming.

        The two were the same object until the default flipped — call sites used
        ``props.faces or FacesConfig()`` and relied on the model default being
        restrictive, so reversing the default quietly reversed the failure mode of
        every missed wiring. Naming the withheld posture is what stops those two
        concerns sharing a definition again.

        ``enabled`` stays true: the feature still EXISTS, its gates are simply shut.
        Returning ``enabled=False`` would additionally undeploy the face nodes, which
        is a louder change than a fallback should make on a caller's behalf.
        """
        return cls(
            enabled=True,
            suggestion_enabled=False,
            enrollment_enabled=False,
            unattended_identities=False,
        )


class SearchTelemetrySection(BaseModel):
    """Search-telemetry retention (merged view of deploy-config.yaml).

    See ``config.models.yaml_models.SearchTelemetryConfig`` for the reasoning. In short: the
    default treats the ``query → impression → click`` stream as a quality-measurement window, and
    it is configurable because fine-tuning a ranking model on this data wants a much longer,
    denser history — deliberately uncapped.
    """

    model_config = ConfigDict(extra="forbid")

    retention_hot_days: int = Field(
        default=_OpenSearch.SEARCH_TELEMETRY_DEFAULT_HOT_DAYS,
        ge=1,
        description="ISM hot-state days before the telemetry index rolls over.",
    )
    retention_total_days: int = Field(
        default=_OpenSearch.SEARCH_TELEMETRY_DEFAULT_TOTAL_DAYS,
        ge=2,
        description="Index age at which a telemetry index is deleted.",
    )


class S3AccessLoggingSection(BaseModel):
    """S3 server access logging toggle (merged view of deploy-config.yaml)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(
        default=True, description="Enable S3 server access logging (default: true)."
    )


# The CloudFront edge section is the deploy-config.yaml model itself, not a copy:
# the merged view used to duplicate these classes without their validators, so a
# field added to one silently failed `extra="forbid"` on the other.
CloudFrontWafSection = CloudFrontWafConfig
CloudFrontGeoSection = CloudFrontGeoConfig
CloudFrontEdgeSection = CloudFrontConfigYAML
WebhooksSection = WebhooksConfig
McpAccessSection = McpAccessConfig
EntitiesSection = EntitiesConfig
DownloadsSection = DownloadsConfig
AssetVersionsSection = AssetVersionsConfig


class MergedConfig(BaseModel):
    """Final merged configuration after all layers are applied.

    This is the configuration object passed to CDK stacks.
    Uses STRICT mode (extra="forbid") to catch unexpected fields.

    Attributes:
        deployment: Deployment configuration section
        infrastructure: Infrastructure configuration section
        audit: Audit configuration section
        pipelines: Pipelines configuration section
        agents: Agents configuration section
        cost_retention: Cost-fact retention per storage tier
        api: Shared API gateway / custom-authorizer switches
        cognito: Cognito configuration (from deploy-config.yaml)
        cognito_email_template: Email template configuration (from base-config.json, optional)
        integrations: Integration Service settings (optional credential CMK)
        tags: Custom resource tags applied to all CDK stacks and runtime-provisioned resources
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    deployment: DeploymentSection
    infrastructure: InfrastructureSection
    audit: AuditSection
    pipelines: PipelinesSection
    agents: AgentsSection
    cost_retention: CostRetentionSection = Field(
        default_factory=lambda: CostRetentionSection(),
        description="Cost-fact retention per storage tier",
    )
    api: ApiSection = Field(
        default_factory=lambda: ApiSection(),
        description="Shared API gateway / custom-authorizer switches",
    )
    cognito: CognitoConfig
    cognito_email_template: CognitoEmailTemplate | None = None
    integrations: IntegrationsSection = Field(
        default_factory=lambda: IntegrationsSection(),
        description="Integration Service settings (optional credential CMK)",
    )
    tags: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Custom resource tags (key/value) applied to every CDK stack and to "
            "runtime-provisioned resources (pipeline and connector infrastructure). "
            "S3 objects are never tagged."
        ),
    )
    faces: FacesConfig = Field(default_factory=FacesConfig)
    shots: ShotsConfig = Field(default_factory=ShotsConfig)
    onnx: OnnxConfig = Field(default_factory=OnnxConfig)
    batch_gpu: BatchGpuConfig = Field(default_factory=BatchGpuConfig)
    intent_router: IntentRouterConfig = Field(default_factory=IntentRouterConfig)
    models: ModelsConfig = Field(default_factory=ModelsConfig)
    s3_access_logging: S3AccessLoggingSection = Field(
        default_factory=lambda: S3AccessLoggingSection(),
        description="S3 server access logging toggle (from deploy-config.yaml; default enabled).",
    )
    cloudfront_edge: CloudFrontEdgeSection = Field(
        default_factory=lambda: CloudFrontEdgeSection(),
        description="CloudFront WAF/geo edge config (from deploy-config.yaml).",
    )
    webhooks: WebhooksSection = Field(
        default_factory=lambda: WebhooksSection(),
        description="Inbound webhooks platform ceiling (from deploy-config.yaml).",
    )
    mcp_access: McpAccessSection = Field(
        default_factory=lambda: McpAccessSection(),
        description="MCP client access and the OAuth front (from deploy-config.yaml).",
    )
    entities: EntitiesSection = Field(
        default_factory=lambda: EntitiesSection(),
        description="Entity table retention/protection and Trash timing (from deploy-config.yaml).",
    )
    search_telemetry: SearchTelemetrySection = Field(
        default_factory=lambda: SearchTelemetrySection(),
        description=(
            "Search-telemetry retention (from deploy-config.yaml; default 30d/90d). "
            "Raise for a longer model-fine-tuning history."
        ),
    )
    # The deploy-config.yaml model itself, not a copy, for the reason given above the
    # CloudFront edge section: a duplicate would drift from its validators.
    neptune: NeptuneConfig = Field(
        default_factory=lambda: NeptuneConfig(),
        description="Neptune Serverless sizing (from deploy-config.yaml; default profile dev).",
    )
    downloads: DownloadsSection = Field(
        default_factory=lambda: DownloadsSection(),
        description="Asset downloads: zip retention/tiering, URL lifetime, restores, limits.",
    )
    asset_versions: AssetVersionsSection = Field(
        default_factory=lambda: AssetVersionsSection(),
        description="Asset version retention default.",
    )
    mediaconvert: MediaConvertConfig = Field(
        default_factory=lambda: MediaConvertConfig(),
        description="MediaConvert pipeline queue (from deploy-config.yaml; default 2 feeds).",
    )
    connectors: ConnectorsConfig = Field(
        default_factory=lambda: ConnectorsConfig(),
        description="Connector account-level switches (from deploy-config.yaml; default off).",
    )
    connector_sync: ConnectorSyncConfig = Field(
        default_factory=lambda: ConnectorSyncConfig(),
        description="Connector sync intake reservation and consumer pacing (deploy-config.yaml).",
    )
    reframe: ReframeConfig = Field(
        default_factory=lambda: ReframeConfig(),
        description="Social reframing and smart crop (from deploy-config.yaml; default on).",
    )
    network: NetworkConfig = Field(
        default_factory=lambda: NetworkConfig(),
        description="Existing VPC, endpoints and flow logs (from deploy-config.yaml).",
    )

    @model_validator(mode="after")
    def _validate_feature_block_dependencies(self) -> MergedConfig:
        """Cross-BLOCK dependencies the per-block validators cannot see.

        ``shots.enabled`` requires ``onnx.enabled``: the shot pipeline's embed step
        calls the ONNX inference function, so enabling shots against a disabled
        runtime deploys a pipeline whose middle step has nothing to invoke. Failing
        synth is the only place this is cheap to notice — at runtime it is a
        per-execution error on a pipeline that looks correctly configured.
        """
        # OpenSearch zone awareness spreads data nodes over that many private subnets;
        # an existing VPC may offer only two.
        az_count = self.infrastructure.opensearch.availability_zone_count
        if az_count > self.network.subnet_count:
            raise ValueError(
                f"infrastructure.opensearch.availability_zone_count ({az_count}) exceeds the "
                f"{self.network.subnet_count} private subnets in network.existing_vpc. Lower "
                "availability_zone_count or add a private subnet."
            )
        if self.shots.enabled and not self.onnx.enabled:
            raise ValueError(
                "shots.enabled requires onnx.enabled=true — the shot pipeline's embed step "
                "invokes the ONNX inference function, which is not deployed when the runtime "
                "is off. Either enable onnx or disable shots (the face pipeline falls back to "
                "its built-in dHash cut detection, which is the shipped default anyway)."
            )
        return self


#: Services whose proven role the authorizer can bind.
#: An X-Source-Service id: lower-case words joined by hyphens.
_SERVICE_ID = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")


class ApiSection(BaseModel):
    """Shared API-gateway / custom-authorizer configuration section.

    Attributes:
        rate_limiting_enabled: Whether the custom authorizer meters each request
            against the shared DynamoDB rate-limit counters. **Off by default.**
            Metering is a capacity control rather than an authorization decision
            — the limits it enforces are permissive backstops against runaway
            callers — so a new or load-testing environment does not throttle
            itself, and the counter writes stay off the hot path until an
            operator opts in. Enabling it does NOT change who may call what:
            authentication, route capabilities, API-key IP allowlists and
            API-key resource scopes apply either way. While off, the authorizer
            is not granted write access to the counter table at all.
    """

    model_config = ConfigDict(extra="forbid")

    rate_limiting_enabled: bool = Field(
        default=False,
        description=(
            "Enable per-principal request metering in the custom authorizer. "
            "Off by default; set true per environment to start counting "
            "requests. No other auth behaviour depends on it."
        ),
    )
    caller_proof_required: list[str] = Field(
        default_factory=lambda: ["*"],
        description=(
            "Service ids that must send an X-ML-Caller-Proof (a presigned STS "
            "GetCallerIdentity) for the custom authorizer to accept their calls. "
            'Default ["*"]: every service. "!id" exempts one service '
            '(["*", "!connector-worker"]); [] requires none, and a call with no '
            "proof is then accepted and counted as UnprovenServiceCall. Services "
            "without a binding of their own must prove a tagged platform role."
        ),
    )

    @field_validator("caller_proof_required")
    @classmethod
    def _service_ids(cls, value: list[str]) -> list[str]:
        bad = sorted(v for v in value if v != "*" and not _SERVICE_ID.match(v.removeprefix("!")))
        if bad:
            raise ValueError(f"api.caller_proof_required names malformed service ids: {bad}")
        return value


class CostRetentionSection(BaseModel):
    """Cost-fact retention per storage tier.

    Each domain records the cost of what it consumed into its own store, then
    publishes to its own Iceberg namespace for the conformed cross-domain views.
    These durations drive that tiering, so a dev environment can keep days where
    production keeps months.

    The hot window is deliberately short: it serves the live UI and per-invocation
    drill-down, not the system of record. The DURABLE record is the cold tier,
    which is why hot expiry must never be the only copy of a cost — the archiver
    writes cold before the hot row is deleted.

    Attributes:
        hot_days: DynamoDB TTL on per-invocation cost facts.
        warm_hot_days: OpenSearch ISM days in the hot state before rollover.
        warm_total_days: ISM age at which the warm index is deleted.
        cold_days: Iceberg retention. 0 means never expire, because cost history
            is the chargeback audit trail and silently expiring it is not a
            default anyone should inherit.
    """

    model_config = ConfigDict(extra="forbid")

    hot_days: int = Field(
        default=7,
        ge=1,
        le=35,
        description=(
            "DynamoDB TTL days for per-invocation cost facts. The cap is OUR policy, "
            "not an AWS limit: DynamoDB TTL accepts any future timestamp. 35 matches "
            "the PITR maximum so a hot row can never outlive the window in which it "
            "could be recovered, and it keeps the hot tier a live-UI window rather "
            "than a second system of record — the cold tier is the durable copy"
        ),
    )
    warm_hot_days: int = Field(default=30, ge=1, description="ISM hot-state days")
    warm_total_days: int = Field(default=90, ge=1, description="ISM age at deletion")
    invocations_warm_hot_days: int = Field(
        default=30, ge=1, description="ISM hot-state days for the invocations fast tier"
    )
    invocations_warm_total_days: int = Field(
        default=90, ge=1, description="ISM age at deletion for the invocations fast tier"
    )
    prompt_usage_rollup_days: int = Field(
        default=400, ge=1, description="TTL of the prompt usage rollups"
    )
    cold_days: int = Field(default=0, ge=0, description="Iceberg retention days; 0 = never expire")
    cold_storage_class: Literal["STANDARD", "INTELLIGENT_TIERING"] = Field(
        default="INTELLIGENT_TIERING",
        description=(
            "S3 Tables storage class for cold tables. INTELLIGENT_TIERING tiers "
            "files Frequent -> Infrequent (30 days unaccessed) -> Archive Instant "
            "Access (90 days), all at millisecond latency with no retrieval fees, "
            "and confines compaction cost to the Frequent tier. IMMUTABLE per "
            "table: a table created STANDARD can only change by being recreated."
        ),
    )
    cold_partition_granularity: Literal["hour", "day", "month"] = Field(
        default="day",
        description=(
            "Partition granularity for cold exports, and the unit the retention "
            "DELETE works in. Applied by the Spark writer, because neither "
            "s3tables:CreateTable (schema only) nor Athena's Iceberg DDL (no "
            "partition evolution) can express it."
        ),
    )
    cold_compaction_strategy: Literal["auto", "binpack", "sort", "z-order"] = Field(
        default="sort",
        description=(
            "Compaction strategy for Spark-written cold tables. A new table "
            "defaults to 'auto', which resolves to 'binpack' with no sort order "
            "declared. 'sort' and 'z-order' require a sort order, which only the "
            "Spark writer can declare."
        ),
    )
    cold_compaction_target_file_size_mb: int = Field(
        default=512,
        ge=64,
        le=512,
        description=(
            "Target compacted file size. Files under 128 KB are not eligible for "
            "Intelligent-Tiering auto-tiering, so compacting up is what makes the "
            "tiering apply."
        ),
    )
    register_glue_catalog: bool = Field(
        default=True,
        description=(
            "Ensure the account-level s3tablescatalog federated Glue catalog "
            "exists. Athena cannot read the cold tier until it does, and the "
            "cold-tier provisioner cannot evolve a table's schema either, because "
            "it does so through Athena DDL. It is an account SINGLETON, but the "
            "resource adopts an existing catalog instead of failing, so several "
            "environments per account are fine. Disable only where the S3 Tables "
            "integration is managed out of band."
        ),
    )

    @model_validator(mode="after")
    def _warm_must_outlast_hot(self) -> CostRetentionSection:
        """A warm window shorter than the hot one would delete the searchable
        copy while the live copy still exists, which reads as data loss in the UI.
        """
        if self.warm_total_days <= self.warm_hot_days:
            raise ValueError(
                f"warm_total_days ({self.warm_total_days}) must exceed warm_hot_days "
                f"({self.warm_hot_days}): the warm state needs a window to exist in"
            )
        if self.invocations_warm_total_days <= self.invocations_warm_hot_days:
            raise ValueError(
                f"invocations_warm_total_days ({self.invocations_warm_total_days}) must "
                f"exceed invocations_warm_hot_days ({self.invocations_warm_hot_days}): the "
                "warm state needs a window to exist in"
            )
        if self.cold_days and self.cold_days <= self.warm_total_days:
            raise ValueError(
                f"cold_days ({self.cold_days}) must exceed warm_total_days "
                f"({self.warm_total_days}) or be 0: a cold tier that expires before "
                "the warm one is not an archive"
            )
        return self
