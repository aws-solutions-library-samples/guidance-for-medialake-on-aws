"""Pydantic models for deploy-config.yaml validation.

This module defines the models for validating the root deployment configuration
file (deploy-config.yaml) which defines environments and optional S3 bucket
for configuration storage.

Environment names must be 1-4 lowercase letters (e.g., 'dev', 'stg', 'prod', 'qa').
This keeps stack names short and allows any environment name without pre-definition.

Models:
    CognitoInitialUser: Initial Cognito user configuration
    CognitoConfig: Cognito configuration for an environment
    NeptuneConfig: Neptune Serverless sizing profile and overrides
    EnvironmentConfig: Per-environment configuration from YAML
    DeploymentConfigYAML: Root deployment configuration

Example deploy-config.yaml:
    config_bucket: medialake-config-bucket  # Optional, omit for local mode
    resource_prefix: ml2                    # Optional global naming prefix
    environments:
      dev:
        aws_region: us-west-2
        resource_prefix: ml2dev             # Optional per-environment override
        cognito:
          initial_user:
            first_name: Admin
            last_name: User
            email: admin@example.com
      prod:
        aws_region: us-east-1
        cognito:
          initial_user:
            first_name: Admin
            last_name: User
            email: admin@example.com
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from config.models.network_models import NetworkConfig
from constants import Edge as _Edge
from constants import NeptuneClusterSizing as _NeptuneClusterSizing
from constants import NeptuneServerlessProfiles as _NeptuneProfiles
from constants import OpenSearch as _OpenSearch
from constants import Regions as _Regions

# Valid AWS regions supported by the configuration system. The list lives in the
# region capability table (constants._regions) so the schema, deploy-configure.py and
# per-feature availability cannot disagree.
VALID_AWS_REGIONS: list[str] = list(_Regions.DEPLOYABLE)

# Resource naming prefix: 2-10 lowercase alphanumeric, starting with a letter.
# Must match DeploymentSection.resource_prefix in merged_models.py — a prefix
# set in deploy-config.yaml is injected into deployment.resource_prefix.
RESOURCE_PREFIX_PATTERN = r"^[a-z][a-z0-9]{1,9}$"

#: ``default_claude_model`` names (constants.BedrockModels.CLAUDE_MODELS).
ClaudeModelName = Literal["sonnet-5.5", "sonnet-5", "opus-5.5", "haiku"]
#: ``bedrock_geography`` values (constants.BedrockModels.GEOGRAPHIES).
BedrockGeography = Literal["us", "ca", "eu", "apac", "jp", "au", "in", "global"]


#: Tag keys the platform stamps on every resource itself. Operator tags cannot
#: override them: a stray ``media_lake_env`` would mislabel every resource.
RESERVED_TAG_KEYS = frozenset({"media_lake_resource_prefix", "media_lake_env"})
#: Characters AWS accepts in tag keys and values across services.
_TAG_CHARS = re.compile(r"^[\w\s+=.:/@-]*$")
#: AWS caps resources at 50 tags; the platform adds its own identity and domain tags.
MAX_OPERATOR_TAGS = 40


def _validate_tags(v: dict[str, str] | None) -> dict[str, str] | None:
    """Shared validator for operator resource tags (AWS tag rules, reserved keys)."""
    if v is None:
        return v
    if len(v) > MAX_OPERATOR_TAGS:
        raise ValueError(f"tags: at most {MAX_OPERATOR_TAGS} tags are allowed, got {len(v)}")
    for key, value in v.items():
        if not isinstance(value, str):
            raise ValueError(f"tags.{key}: value must be a string (quote numbers and booleans)")
        if not 1 <= len(key) <= 128:
            raise ValueError(f"tags: key '{key}' must be 1-128 characters")
        if len(value) > 256:
            raise ValueError(f"tags.{key}: value must be at most 256 characters")
        if key.lower().startswith("aws:"):
            raise ValueError(f"tags: key '{key}' uses the reserved 'aws:' prefix")
        if key in RESERVED_TAG_KEYS:
            raise ValueError(f"tags: key '{key}' is set by the platform and cannot be overridden")
        if not _TAG_CHARS.match(key) or not _TAG_CHARS.match(value):
            raise ValueError(
                f"tags.{key}: keys and values may contain only letters, numbers, spaces "
                "and + - = . _ : / @"
            )
    return v


def _validate_resource_prefix(v: str | None) -> str | None:
    """Shared validator for optional resource_prefix fields."""
    if v is None:
        return v
    if not re.fullmatch(RESOURCE_PREFIX_PATTERN, v):
        raise ValueError(
            f"resource_prefix '{v}' is invalid: use 2-10 lowercase alphanumeric "
            "characters, starting with a letter (e.g. 'ml2', 'mlake')"
        )
    return v


class CognitoInitialUser(BaseModel):
    """Initial Cognito user configuration.

    Defines the first user to be created in the Cognito User Pool
    during deployment.

    Attributes:
        first_name: User's first name (min 1 character)
        last_name: User's last name (min 1 character)
        email: Valid email address for the user
    """

    model_config = ConfigDict(extra="forbid")

    first_name: str = Field(..., min_length=1, description="First name")
    last_name: str = Field(..., min_length=1, description="Last name")
    email: str = Field(..., description="Valid email address")

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: str) -> str:
        """Validate email format.

        Args:
            v: Email string to validate

        Returns:
            Validated email string

        Raises:
            ValueError: If email format is invalid
        """
        if not v or "@" not in v:
            raise ValueError("Invalid email format: missing '@' symbol")

        parts = v.split("@")
        if len(parts) != 2:
            raise ValueError("Invalid email format: multiple '@' symbols")

        local_part, domain = parts
        if not local_part:
            raise ValueError("Invalid email format: empty local part before '@'")

        if not domain or "." not in domain:
            raise ValueError("Invalid email format: domain must contain at least one '.'")

        domain_parts = domain.split(".")
        if any(not part for part in domain_parts):
            raise ValueError("Invalid email format: empty domain segment")

        return v


class FederatedIdPConfig(BaseModel):
    """A single enterprise identity provider (SAML or OIDC) registered on the pool.

    Enterprise Federation. This is the **deploy-time** IdP contract:
    an authorized admin declares, ahead of time, that federated users of this IdP
    belong in ``tenant_id`` with ``default_teams`` (the explicit provisioning
    contract that reconciles JIT with tenant membership — it is analogous to an invitation, not
    a silent ``default`` fabrication).

    Naming is snake_case everywhere (repo-wide convention); the design-doc
    camelCase (``attributeMapping`` etc.) is doc-only. ``group_mapping`` is the
    canonical name for the external-group → Media Lake team map.

    Attributes:
        idp_id: Cognito provider name (alphanumeric + hyphen, 3-50). Used as the
            ``identity_provider`` value the Hosted UI routes to.
        type: ``SAML`` or ``OIDC`` only (consumer social is permanently out).
        tenant_id: The Media Lake tenant a JIT user of this IdP joins (**required** —
            resolves the tenant-membership seam; a federated user is never a zero-membership user).
        metadata_url: SAML IdP metadata URL (HTTPS). Required for ``SAML``.
        issuer: OIDC issuer URL. Required for ``OIDC``.
        client_id: OIDC client id. Required for ``OIDC``.
        client_secret_ssm: SSM parameter path / Secrets Manager ARN holding the OIDC
            client secret. Required for ``OIDC``. The secret is **never** inline.
        attribute_mapping: IdP assertion attribute → Cognito attribute (must include
            ``email``; include the external-group claim so JIT can read it).
        group_mapping: External group name → Media Lake team name (platform-owned).
            An asserted group that maps to nothing grants no team and no permission.
        default_teams: Teams assigned to a JIT user with no mapped group (fail-closed
            fallback).
        jit_provisioning: Whether first-login JIT provisioning is enabled (default true).
    """

    model_config = ConfigDict(extra="forbid")

    idp_id: str = Field(..., min_length=3, max_length=50, description="Cognito provider name")
    type: str = Field(..., description="SAML or OIDC")
    tenant_id: str = Field(..., min_length=1, description="Media Lake tenant for JIT users")
    metadata_url: str | None = Field(None, description="SAML metadata URL (HTTPS)")
    issuer: str | None = Field(None, description="OIDC issuer URL")
    client_id: str | None = Field(None, description="OIDC client id")
    client_secret_ssm: str | None = Field(
        None, description="SSM path / Secrets Manager ARN for the OIDC client secret"
    )
    attribute_mapping: dict[str, str] = Field(
        default_factory=dict, description="IdP assertion attribute → Cognito attribute"
    )
    group_mapping: dict[str, str] = Field(
        default_factory=dict, description="External group name → Media Lake team name"
    )
    default_teams: list[str] = Field(
        default_factory=list, description="Teams for a JIT user with no mapped group"
    )
    jit_provisioning: bool = Field(True, description="Enable first-login JIT provisioning")

    @field_validator("idp_id")
    @classmethod
    def validate_idp_id(cls, v: str) -> str:
        """Reject anything but alphanumeric + hyphen (Cognito provider-name rules)."""
        if not all(c.isalnum() or c == "-" for c in v):
            raise ValueError(f"idp_id '{v}' must contain only alphanumeric characters and hyphens")
        return v

    @field_validator("type")
    @classmethod
    def validate_type(cls, v: str) -> str:
        """Only SAML/OIDC are allowed; consumer social is permanently out."""
        if v not in ("SAML", "OIDC"):
            raise ValueError(f"IdP type '{v}' is not supported. Use 'SAML' or 'OIDC'.")
        return v

    @field_validator("metadata_url", "client_secret_ssm")
    @classmethod
    def validate_no_inline_secret(cls, v: str | None) -> str | None:
        """SAML metadata must be HTTPS; secret paths must not look like inline secrets."""
        if v is None:
            return v
        return v

    @model_validator(mode="after")
    def validate_type_specific_fields(self) -> FederatedIdPConfig:
        """Enforce the SAML-vs-OIDC required-field contract and secret hygiene.

        - SAML: ``metadata_url`` required and HTTPS.
        - OIDC: ``issuer`` + ``client_id`` + ``client_secret_ssm`` required; the
          secret is a reference (SSM path or Secrets Manager ARN), never inline.
        """
        if self.type == "SAML":
            if not self.metadata_url:
                raise ValueError(f"SAML IdP '{self.idp_id}' requires 'metadata_url'")
            if not self.metadata_url.lower().startswith("https://"):
                raise ValueError(f"SAML IdP '{self.idp_id}' metadata_url must be an HTTPS URL")
        elif self.type == "OIDC":
            missing = [
                name
                for name, value in (
                    ("issuer", self.issuer),
                    ("client_id", self.client_id),
                    ("client_secret_ssm", self.client_secret_ssm),
                )
                if not value
            ]
            if missing:
                raise ValueError(f"OIDC IdP '{self.idp_id}' requires: {', '.join(missing)}")
            # The secret must be a reference (SSM path starts with '/', or an ARN),
            # never an inline literal value.
            secret = self.client_secret_ssm or ""
            if not (secret.startswith("/") or secret.startswith("arn:")):
                raise ValueError(
                    f"OIDC IdP '{self.idp_id}' client_secret_ssm must be an SSM parameter "
                    "path (starting with '/') or a Secrets Manager ARN — never an inline secret"
                )
        return self


class FederationConfig(BaseModel):
    """Enterprise federation configuration.

    Attributes:
        idps: List of deploy-time-configured SAML/OIDC identity providers.
    """

    model_config = ConfigDict(extra="forbid")

    idps: list[FederatedIdPConfig] = Field(default_factory=list, description="Configured IdPs")

    @model_validator(mode="after")
    def validate_unique_idp_ids(self) -> FederationConfig:
        """Reject duplicate ``idp_id`` values (they become Cognito provider names)."""
        ids = [idp.idp_id for idp in self.idps]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate idp_id values are not allowed in federation.idps")
        return self


def _validate_rate_limit(value: int, field_name: str) -> int:
    if not _Edge.RATE_LIMIT_MIN <= value <= _Edge.RATE_LIMIT_MAX:
        raise ValueError(
            f"{field_name} must be between {_Edge.RATE_LIMIT_MIN} and "
            f"{_Edge.RATE_LIMIT_MAX} (AWS WAF rate-based rule limits), got {value}"
        )
    return value


class WafLoggingConfig(BaseModel):
    """WAF request logging to a CloudWatch log group (``aws-waf-logs-*``)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=True, description="Log WAF requests (default: true).")
    retention_days: int = Field(
        default=_Edge.DEFAULT_WAF_LOG_RETENTION_DAYS,
        ge=1,
        description="CloudWatch retention for the WAF log group (days).",
    )


class CognitoWafConfig(BaseModel):
    """REGIONAL WAF WebACL on the Cognito user pool (sign-in, token, hosted UI,
    password recovery). On by default; complements Cognito threat protection with a
    per-source-IP rate limit and the AWS IP reputation list."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=True, description="Attach a WAF WebACL to the user pool.")
    rate_limit_per_5min: int = Field(
        default=_Edge.COGNITO_RATE_LIMIT_PER_5MIN,
        description="Per-source-IP request limit per 5 minutes before WAF blocks.",
    )
    logging: WafLoggingConfig = Field(default_factory=WafLoggingConfig)

    @field_validator("rate_limit_per_5min")
    @classmethod
    def validate_rate_limit(cls, v: int) -> int:
        return _validate_rate_limit(v, "cognito.waf.rate_limit_per_5min")


class CognitoConfig(BaseModel):
    """Cognito configuration for an environment.

    Attributes:
        initial_user: Configuration for the initial Cognito user
        federation: Optional enterprise federation (SAML/OIDC) configuration
        password_min_length: Minimum password length for the user pool
    """

    model_config = ConfigDict(extra="forbid")

    initial_user: CognitoInitialUser
    federation: FederationConfig | None = None
    waf: CognitoWafConfig = Field(default_factory=CognitoWafConfig)
    mfa: str = Field(
        default="optional",
        pattern=r"^(off|optional|required)$",
        description=(
            "MFA mode for the user pool: 'optional' (default — TOTP available but "
            "not forced), 'required' (every user must set up MFA), or 'off'."
        ),
    )
    password_min_length: int = Field(
        default=14,
        ge=8,
        le=99,
        description=(
            "Minimum password length for the user pool (default 14). Cognito builds "
            "the initial temporary password from this policy, so a higher value gives "
            "longer temporary passwords. Cognito allows 6 to 99; 8 is the floor here."
        ),
    )


def _validate_kms_key_arn(value: str | None, field_name: str) -> str | None:
    """Validate a KMS *key* ARN, allowing ``None`` and ``""``.

    Checked structurally rather than by prefix alone: a malformed key ARN, an alias
    ARN, or an ARN for another service would otherwise surface as an opaque Secrets
    Manager/KMS failure on the first credential write, long after deploy.

    Accepts ``arn:{partition}:kms:{region}:{account}:key/{id}``. Alias ARNs are
    rejected because Secrets Manager stores the resolved key and an alias can be
    repointed underneath it.
    """
    if value is None or value == "":
        return value

    parts = value.split(":", 5)
    if len(parts) != 6 or parts[0] != "arn" or parts[2] != "kms":
        raise ValueError(
            f"{field_name} must be a KMS key ARN "
            f"(arn:aws:kms:<region>:<account>:key/<key-id>), got '{value}'"
        )
    if not parts[1]:
        raise ValueError(f"{field_name} must include an ARN partition, got '{value}'")
    if not parts[3] or not parts[4]:
        raise ValueError(f"{field_name} must include both region and account, got '{value}'")
    resource = parts[5]
    if not resource.startswith("key/") or not resource[len("key/") :]:
        raise ValueError(
            f"{field_name} must reference a key resource (key/<key-id>), not "
            f"'{resource}' — alias ARNs are rejected because an alias can be "
            f"repointed after the secret is encrypted"
        )
    return value


# ISO 3166-1 alpha-2 country code shape (two uppercase letters). Full validity
# is enforced by CloudFront at deploy time; this catches obvious typos early.
_COUNTRY_CODE_RE = re.compile(r"^[A-Z]{2}$")

# Hostname shape (labels of letters/digits/hyphens, at least one dot). CloudFront and
# ACM do the authoritative check; this catches typos at config load.
_DOMAIN_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


class S3AccessLoggingConfig(BaseModel):
    """Per-environment S3 server access logging toggle.

    Server access logging is ON by default (opt-out). When enabled, data and
    artifact buckets write partitioned access logs to the centralized logs
    bucket. Set ``enabled: false`` to opt a whole environment out.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(
        default=True,
        description="Enable S3 server access logging for data/artifact buckets (default: true).",
    )


class SearchTelemetryConfig(BaseModel):
    """Per-environment retention for the search telemetry stream.

    The ``query → impression → click`` stream is implicit relevance-judgement data. The shipped
    default keeps **one year**, because this stream is treated as training data: fine-tuning a
    ranking model on it wants a long, dense history, and retention can only be widened BEFORE the
    data ages out — ISM snapshots its policy onto an index when it starts managing it, so raising
    this later does not resurrect what an earlier index already deleted.

    Lowering it is equally supported and is right for a deployment that only wants a
    quality-MEASUREMENT window, or for a sandbox that does not want a year of disk: a judgement
    describes a corpus, a ranking configuration and a search-profile revision that age out. The
    upper bound is deliberately open.

    **The defaults are the shipped ISM constants, not literals.** They were spelled out here once
    and drifted the moment the policy changed — caught by
    ``test_the_yaml_model_defaults_to_the_shipped_policy``, which exists because a config default
    that disagrees with the policy it configures produces an environment nobody asked for.

    The two knobs mirror the ISM state machine and the ``cost_retention`` vocabulary already used
    here: ``retention_hot_days`` is when an index rolls over, ``retention_total_days`` is when it
    is deleted.

    Both are ``min_index_age``, so the floor is measured from an index's CREATION rather than from
    an event's timestamp. An index that rolled early on size therefore holds its oldest events
    slightly longer than ``retention_total_days`` — never less, which is the direction that
    matters for a retention promise.

    Raising this is not free: the stream carries one impression per search plus one document per
    click, so a long window on a busy tenant is real storage. Nothing here caps it, because the
    person configuring a fine-tuning corpus knows their volume better than a default can.
    """

    model_config = ConfigDict(extra="forbid")

    retention_hot_days: int = Field(
        default=_OpenSearch.SEARCH_TELEMETRY_DEFAULT_HOT_DAYS,
        ge=1,
        description=(
            "Days in the ISM hot state before the telemetry index rolls over. Rollover also "
            "triggers on size/doc-count, whichever comes first."
        ),
    )
    retention_total_days: int = Field(
        default=_OpenSearch.SEARCH_TELEMETRY_DEFAULT_TOTAL_DAYS,
        ge=2,
        description=(
            "Index age at which a telemetry index is deleted. Raise it to keep a longer history "
            "for model fine-tuning, lower it for a measurement-only window — uncapped either way."
        ),
    )

    @model_validator(mode="after")
    def _deletion_must_outlast_rollover(self) -> SearchTelemetryConfig:
        """An index deleted before it rolls would take the live write index with it.

        The same shape of check `cost_retention` makes between its warm tiers, and for a sharper
        reason here: the hot index IS the write target, so deleting at an age below the rollover
        age destroys the index events are actively being written to.
        """
        if self.retention_total_days <= self.retention_hot_days:
            raise ValueError(
                f"search_telemetry.retention_total_days ({self.retention_total_days}) must exceed "
                f"retention_hot_days ({self.retention_hot_days}): an index deleted before it "
                "rolls over is the live write index"
            )
        return self


#: Storage classes a download zip may be written in or moved to, with S3's minimum
#: billable storage duration in days (an object deleted sooner is billed the minimum).
DOWNLOAD_ZIP_STORAGE_CLASSES: dict[str, int] = {
    "STANDARD": 0,
    "INTELLIGENT_TIERING": 0,
    "STANDARD_IA": 30,
    "ONEZONE_IA": 30,
    "GLACIER_IR": 90,
}


#: Classes an S3 lifecycle TRANSITION may only target from day 30 on. Writing an object
#: directly in one of them (``zip_storage_class``) has no such limit.
_IA_TRANSITION_MIN_DAYS_CLASSES = frozenset({"STANDARD_IA", "ONEZONE_IA"})

#: S3's lifecycle transition waterfall for the classes a zip may use: an object can only
#: move to a class later in this order.
_ZIP_WATERFALL = ("STANDARD", "STANDARD_IA", "INTELLIGENT_TIERING", "ONEZONE_IA", "GLACIER_IR")


class DownloadZipTransition(BaseModel):
    """Move download zips to another storage class after ``after_days``."""

    model_config = ConfigDict(extra="forbid")

    storage_class: str = Field(..., description="Target storage class")
    after_days: int = Field(..., ge=0, description="Days after creation")

    @field_validator("storage_class")
    @classmethod
    def _known_class(cls, value: str) -> str:
        upper = value.upper()
        if upper not in DOWNLOAD_ZIP_STORAGE_CLASSES or upper == "STANDARD":
            allowed = sorted(set(DOWNLOAD_ZIP_STORAGE_CLASSES) - {"STANDARD"})
            raise ValueError(f"downloads.zip_transitions storage_class must be one of {allowed}")
        return upper


class MediaConvertConfig(BaseModel):
    """MediaConvert pipeline queue settings.

    ``max_concurrent_feeds`` is the number of Elemental Inference feeds (smart-crop
    analysis for social reframing) the queue may run at once. MediaConvert refuses a
    queue whose value exceeds the account's "Active feeds per account" Service Quota in
    the region, which defaults to 2, so the default is that floor. Raise it together
    with a quota increase; the quota is the sum over every queue in the account.
    """

    model_config = ConfigDict(extra="forbid")

    max_concurrent_feeds: int = Field(
        default=2,
        ge=1,
        le=100,
        description=(
            "Elemental Inference feeds the pipeline queue runs at once. Must not exceed the "
            "account's 'Active feeds per account' MediaConvert quota (default 2)."
        ),
    )


class ConnectorsConfig(BaseModel):
    """Account-level switches for connector types that need something turned on in AWS.

    ``outbound_identity_federation`` turns on AWS IAM outbound identity federation for the
    account, which a connector type that signs in to the customer's cloud with an AWS-issued
    token (``sts:GetWebIdentityToken``) needs. On: a deploy-time resource turns the feature on
    (when it is not already) and reads the account's issuer address, which the connectors API
    serves to the customer's setup. Off (the default): nothing is created, and a connector
    type that needs the issuer shows its setup as unavailable.

    The feature is account-wide and is never turned off by Media Lake: setting this back to
    false, deleting the stack or a rollback leaves it on, because other things in the account
    may rely on it. Turn it off in IAM if that is wanted.
    """

    model_config = ConfigDict(extra="forbid")

    outbound_identity_federation: bool = Field(
        default=False,
        description=(
            "Turn on AWS IAM outbound identity federation for the account and give the "
            "connectors API its issuer address (needed by connector types that sign in to "
            "the customer's cloud with an AWS-issued token). Account-wide; never turned off "
            "by Media Lake."
        ),
    )


class ConnectorSyncConfig(BaseModel):
    """How a connector sync feeds its backlog downstream.

    S3 Batch lists the bucket and calls an intake Lambda once per object. That
    Lambda is created for each sync with ``intake_reserved_concurrency`` reserved,
    so Batch is never throttled when the rest of the account is busy (a throttled
    Batch backs off about 6 minutes at a time); it only puts objects on the sync
    work queue. Keep the reservation above Batch's own pace: on dev a 5,088-object
    job peaked at 199 (each new intake container's ~0.5 s cold start), so 150
    throttled Batch 649 times and stalled it 6 minutes, and 300 never throttled. It is deleted when the
    sync succeeds, and kept for ``failed_sync_retention_days`` when it fails.

    A shared consumer reads the work queue (standard SQS, no FIFO) and looks each
    object up. ``consumer_max_concurrency`` is how many of its batches run at once
    and so how fast the backlog reaches the connector worker and the pipelines.
    """

    model_config = ConfigDict(extra="forbid")

    intake_reserved_concurrency: int = Field(
        default=300,
        ge=1,
        le=900,
        description="Reserved concurrency of each sync's intake Lambda (S3 Batch's target).",
    )
    consumer_max_concurrency: int = Field(
        default=100,
        ge=2,
        le=1000,
        description="MaximumConcurrency of the work-queue consumer's event source.",
    )
    consumer_reserved_concurrency: int | None = Field(
        default=None,
        ge=2,
        le=900,
        description=(
            "Optional reserved concurrency for the consumer, so the backlog keeps moving "
            "when the account is busy. Taken from the account permanently; must be at "
            "least consumer_max_concurrency."
        ),
    )
    consumer_batch_size: int = Field(
        default=10, ge=1, le=10000, description="Work-queue messages per consumer invocation."
    )
    consumer_batching_window_seconds: int = Field(
        default=1,
        ge=0,
        le=300,
        description="Seconds the event source waits to fill a batch (required above 10).",
    )
    lookup_concurrency: int = Field(
        default=8, ge=1, le=64, description="Asset lookups each consumer invocation runs at once."
    )
    failed_sync_retention_days: int = Field(
        default=7,
        ge=1,
        le=14,
        description="Days a failed sync's intake Lambda (and its reservation) is kept for a retry.",
    )

    @model_validator(mode="after")
    def _consistent(self) -> ConnectorSyncConfig:
        if self.consumer_batch_size > 10 and self.consumer_batching_window_seconds < 1:
            raise ValueError("consumer_batch_size above 10 needs a batching window of at least 1 s")
        if (
            self.consumer_reserved_concurrency is not None
            and self.consumer_reserved_concurrency < self.consumer_max_concurrency
        ):
            raise ValueError(
                "consumer_reserved_concurrency must be at least consumer_max_concurrency"
            )
        return self


class AssetVersionsConfig(BaseModel):
    """Deploy-wide default for how many versions of an asset's source are kept.

    A connector inherits this unless it sets its own
    ``versionRetention``. The count is SOURCE versions, the current one included;
    derived representations follow their source version. Media Lake never deletes
    a customer's S3 objects or versions: retention prunes the catalog's history
    rows and Media Lake's own derivative bytes only.

    * ``fixed`` keeps ``default_max_versions``.
    * ``match_s3`` follows the bucket: unversioned keeps 1; a lifecycle rule with
      ``NewerNoncurrentVersions = N`` keeps N + 1; a days-only rule keeps
      ``match_s3_fallback_max_versions`` and also drops a version when S3 expires it.
    """

    model_config = ConfigDict(extra="forbid")

    default_mode: Literal["fixed", "match_s3"] = Field(
        "fixed", description="How a connector that inherits retention decides its limit"
    )
    default_max_versions: int = Field(
        10, ge=0, le=1000, description="Source versions kept, current included; 0 = unlimited"
    )
    match_s3_fallback_max_versions: int = Field(
        10,
        ge=1,
        le=1000,
        description="Versions kept under match_s3 when the bucket's lifecycle gives no count",
    )

    def lambda_env(self) -> dict[str, str]:
        """The environment the Asset and Connector services read."""
        return {
            "ASSET_VERSIONS_DEFAULT_MODE": self.default_mode,
            "ASSET_VERSIONS_DEFAULT_MAX": str(self.default_max_versions),
            "ASSET_VERSIONS_MATCH_S3_FALLBACK_MAX": str(self.match_s3_fallback_max_versions),
        }


class ReframeConfig(BaseModel):
    """Social reframing and smart crop (Elemental Inference through MediaConvert).

    ``enabled: false`` turns the feature off for the whole deployment:

    - the asset page shows no Reframe button,
    - the reframe default pipelines (Social Reframe, Smart Crop Analyze and the batch
      download of their renditions) are not hydrated; they stay in the catalog,
    - no MediaConvert queue is created and no Elemental Inference permission is
      granted. Pipeline jobs and download segment clips run on the account's
      ``Default`` queue, which MediaConvert creates itself.

    Use it where the feature is unwanted, or in an account that may not call
    ``mediaconvert:CreateQueue`` or Elemental Inference, for example when a service
    control policy denies them. Pipelines already hydrated are kept when it is
    turned off later.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(
        default=True,
        description=(
            "Offer social reframing and smart crop. false = no Reframe button, no reframe "
            "default pipelines, no MediaConvert queues (jobs use the Default queue)."
        ),
    )


class DownloadsConfig(BaseModel):
    """Per-environment asset-download settings (asset-downloads plan, DEC-5/9/10).

    Zips are written under the downloads bucket's ``tenants/`` prefix and expire after
    ``zip_retention_days``. ``zip_storage_class`` and ``zip_transitions`` tier that
    prefix: for a longer retention, ``INTELLIGENT_TIERING`` from day 0 is the
    recommended class because it has no minimum storage duration. Job scratch
    (``work/``) always expires after one day and incomplete multipart uploads are
    aborted after ``abort_incomplete_multipart_days``.

    ``presign_ttl_seconds`` is how long a download URL may be STARTED: S3 checks
    expiry when a request begins, so a long download is not cut off, but a resume
    after expiry needs a new URL (the UI mints one on click).
    """

    model_config = ConfigDict(extra="forbid")

    zip_retention_days: int = Field(5, ge=1, le=3650, description="Days a zip is kept")
    zip_storage_class: str = Field("STANDARD", description="Storage class zips are written in")
    zip_transitions: list[DownloadZipTransition] = Field(
        default_factory=list, description="Lifecycle transitions for the zip prefix"
    )
    abort_incomplete_multipart_days: int = Field(1, ge=1, le=30)
    presign_ttl_seconds: int = Field(3600, ge=60, le=43200)
    restore_days: int = Field(7, ge=1, le=365, description="Days a restored copy stays readable")
    restore_default_tier: Literal["Expedited", "Standard", "Bulk"] = "Standard"
    fast_tier_max_bytes: int = Field(2 * 1024**3, ge=0)
    fast_tier_max_files: int = Field(500, ge=0)
    max_job_bytes: int | None = Field(None, ge=1, description="None means no byte cap")
    max_job_files: int = Field(10_000, ge=1, le=100_000)
    #: A browser download is one GET and S3 serves at most 5 TB in one GET, so larger
    #: selections are split into standalone zip volumes of at most this size.
    max_archive_bytes: int = Field(5 * 1000**4, ge=5 * 1024**2, le=5 * 1000**4)
    #: Segment clips (rendered by MediaConvert) per download job, and their total
    #: media duration. Rendering is billed per output minute.
    max_job_segments: int = Field(100, ge=1, le=1000)
    max_render_seconds: int = Field(4 * 3600, ge=60, le=48 * 3600)

    @field_validator("zip_storage_class")
    @classmethod
    def _known_class(cls, value: str) -> str:
        upper = value.upper()
        if upper not in DOWNLOAD_ZIP_STORAGE_CLASSES:
            raise ValueError(
                f"downloads.zip_storage_class must be one of {sorted(DOWNLOAD_ZIP_STORAGE_CLASSES)}"
            )
        return upper

    @model_validator(mode="after")
    def _tiering_must_pay_for_itself(self) -> DownloadsConfig:
        """Refuse a class whose minimum billable duration outlives the zip.

        Standard-IA bills 30 days and Glacier Instant Retrieval 90 even for an object
        deleted on day 5, so moving a 5-day zip into either costs more than leaving it
        in Standard. A misconfiguration this costly is cheaper to catch at synth.
        """
        candidates = [(self.zip_storage_class, 0)] + [
            (t.storage_class, t.after_days) for t in self.zip_transitions
        ]
        # S3 moves objects only DOWN its transition waterfall
        # (STANDARD -> STANDARD_IA -> INTELLIGENT_TIERING -> ONEZONE_IA -> GLACIER_IR),
        # so each transition, in day order, must target a class strictly lower than the
        # one before it — starting from the class zips are written in. Anything else is
        # accepted by CDK and rejected by S3 at deploy time.
        previous_class, previous_day = self.zip_storage_class, -1
        for t in sorted(self.zip_transitions, key=lambda x: x.after_days):
            if t.after_days == previous_day:
                raise ValueError(
                    f"downloads.zip_transitions has two transitions on day {t.after_days}"
                )
            if _ZIP_WATERFALL.index(t.storage_class) <= _ZIP_WATERFALL.index(previous_class):
                raise ValueError(
                    f"downloads.zip_transitions: S3 cannot move objects from {previous_class} "
                    f"to {t.storage_class}; transitions must follow "
                    f"{' -> '.join(_ZIP_WATERFALL)}"
                )
            previous_class, previous_day = t.storage_class, t.after_days
        for t in self.zip_transitions:
            # An S3 lifecycle rule refuses a transition into an IA class before day 30;
            # CloudFormation would reject the bucket at deploy time, not at synth.
            if t.storage_class in _IA_TRANSITION_MIN_DAYS_CLASSES and t.after_days < 30:
                raise ValueError(
                    f"downloads.zip_transitions to {t.storage_class} must be at day 30 or "
                    f"later (an S3 lifecycle rule), got day {t.after_days}"
                )
        # Each class is measured until the NEXT transition (or expiry for the last one):
        # an object moved on after 10 days in Standard-IA is still billed its 30, and S3
        # refuses to move it out of an IA class before it has been there 30 days.
        ordered = sorted(candidates, key=lambda c: c[1])
        for i, (storage_class, after) in enumerate(ordered):
            minimum = DOWNLOAD_ZIP_STORAGE_CLASSES[storage_class]
            if after >= self.zip_retention_days:
                raise ValueError(
                    f"downloads.zip_transitions to {storage_class} at day {after} never runs: "
                    f"zips expire on day {self.zip_retention_days}"
                )
            until = ordered[i + 1][1] if i + 1 < len(ordered) else self.zip_retention_days
            if minimum and until - after < minimum:
                raise ValueError(
                    f"downloads: {storage_class} bills a {minimum}-day minimum, but zips only "
                    f"stay {until - after} day(s) in it. Use STANDARD or INTELLIGENT_TIERING "
                    "(no minimum), move the next transition later, or raise zip_retention_days."
                )
        return self

    def lambda_env(self) -> dict[str, str]:
        """The environment the download Lambdas read (see ``infra/download_wiring.py``)."""
        return {
            "DOWNLOADS_PRESIGN_TTL_SECONDS": str(self.presign_ttl_seconds),
            "DOWNLOADS_ZIP_RETENTION_DAYS": str(self.zip_retention_days),
            "DOWNLOADS_ZIP_STORAGE_CLASS": self.zip_storage_class,
            "DOWNLOADS_RESTORE_DAYS": str(self.restore_days),
            "DOWNLOADS_RESTORE_DEFAULT_TIER": self.restore_default_tier,
            "DOWNLOADS_FAST_TIER_MAX_BYTES": str(self.fast_tier_max_bytes),
            "DOWNLOADS_FAST_TIER_MAX_FILES": str(self.fast_tier_max_files),
            "DOWNLOADS_MAX_JOB_BYTES": str(self.max_job_bytes or 0),
            "DOWNLOADS_MAX_JOB_FILES": str(self.max_job_files),
            "DOWNLOADS_MAX_ARCHIVE_BYTES": str(self.max_archive_bytes),
            "DOWNLOADS_MAX_JOB_SEGMENTS": str(self.max_job_segments),
            "DOWNLOADS_MAX_RENDER_SECONDS": str(self.max_render_seconds),
        }


_ACCOUNT_ID_RE = re.compile(r"^\d{12}$")


def _arn_parts(value: str, field_name: str, service: str) -> list[str]:
    parts = value.split(":", 5)
    if len(parts) != 6 or parts[0] != "arn" or not parts[1] or parts[2] != service:
        raise ValueError(f"{field_name} must be an ARN for {service}, got '{value}'")
    return parts


def _validate_cloudfront_web_acl_arn(value: str | None) -> str | None:
    """A CloudFront distribution only accepts a CLOUDFRONT-scope (global) WebACL,
    and those exist only in us-east-1: ``arn:aws:wafv2:us-east-1:<acct>:global/webacl/...``.
    A REGIONAL ACL ARN is accepted by CDK and rejected by CloudFront mid-deploy."""
    if value is None or value == "":
        return None
    parts = _arn_parts(value, "cloudfront.waf.web_acl_arn", "wafv2")
    if parts[3] != _Edge.REGION or not parts[5].startswith("global/webacl/"):
        raise ValueError(
            "cloudfront.waf.web_acl_arn must be a CLOUDFRONT-scope WebACL "
            f"(arn:aws:wafv2:{_Edge.REGION}:<account>:global/webacl/<name>/<id>), got '{value}'"
        )
    return value


class CloudFrontWafConfig(BaseModel):
    """Per-environment CloudFront WAF (AWS WAFv2).

    WAF is ON by default (opt-out) and uses the AWS managed baseline rule groups.
    The WebACL is CLOUDFRONT-scope, which AWS only allows in us-east-1, so it is
    created by the environment's ``{prefix}-{env}-EdgeStack`` (always us-east-1)
    whatever the environment's ``aws_region`` is. Each environment gets its own ACL.

    ``web_acl_arn`` attaches an existing CLOUDFRONT-scope ACL instead (for example
    one managed by a security team); no ACL is then created.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(
        default=True,
        description="Attach an AWS WAF WebACL (managed default rules) to CloudFront (default: true).",
    )
    web_acl_arn: str | None = Field(
        default=None,
        description="Existing CLOUDFRONT-scope WebACL ARN (us-east-1) to attach instead of creating one.",
    )
    rate_limit_per_5min: int = Field(
        default=_Edge.CLOUDFRONT_RATE_LIMIT_PER_5MIN,
        description="Per-source-IP request limit per 5 minutes before WAF blocks.",
    )
    password_reset_rate_limit_per_5min: int = Field(
        default=_Edge.PASSWORD_RESET_RATE_LIMIT_PER_5MIN,
        description=(
            "Per-source-IP limit per 5 minutes on the public password-reset routes "
            "(/v1/password-reset/request and /confirm), answered 429."
        ),
    )
    logging: WafLoggingConfig = Field(default_factory=WafLoggingConfig)

    @field_validator("password_reset_rate_limit_per_5min")
    @classmethod
    def validate_password_reset_rate_limit(cls, v: int) -> int:
        return _validate_rate_limit(v, "cloudfront.waf.password_reset_rate_limit_per_5min")

    @field_validator("web_acl_arn")
    @classmethod
    def validate_web_acl_arn(cls, v: str | None) -> str | None:
        return _validate_cloudfront_web_acl_arn(v)

    @field_validator("rate_limit_per_5min")
    @classmethod
    def validate_rate_limit(cls, v: int) -> int:
        return _validate_rate_limit(v, "cloudfront.waf.rate_limit_per_5min")


class CloudFrontCustomDomainConfig(BaseModel):
    """Per-environment custom domain for the UI distribution.

    ``domain_name`` + a Route 53 hosted zone creates the alias record. The
    certificate must be in us-east-1 (CloudFront only reads certificates there):
    either pass ``certificate_arn``, or omit it and EdgeStack issues a
    DNS-validated certificate in the hosted zone.
    """

    model_config = ConfigDict(extra="forbid")

    domain_name: str = Field(..., description="Custom domain, e.g. app.example.com")
    hosted_zone_id: str | None = Field(None, description="Route 53 hosted zone id")
    hosted_zone_name: str | None = Field(None, description="Route 53 hosted zone name")
    certificate_arn: str | None = Field(
        None, description="Existing us-east-1 ACM certificate ARN covering domain_name"
    )

    @field_validator("domain_name")
    @classmethod
    def validate_domain_name(cls, v: str) -> str:
        v = v.strip().lower().rstrip(".")
        if not _DOMAIN_RE.match(v):
            raise ValueError(f"cloudfront.custom_domain.domain_name '{v}' is not a valid domain")
        return v

    @field_validator("certificate_arn")
    @classmethod
    def validate_certificate_arn(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return None
        parts = _arn_parts(v, "cloudfront.custom_domain.certificate_arn", "acm")
        if parts[3] != _Edge.REGION or not parts[5].startswith("certificate/"):
            raise ValueError(
                "cloudfront.custom_domain.certificate_arn must be an ACM certificate in "
                f"{_Edge.REGION} (CloudFront only reads certificates there), got '{v}'"
            )
        return v

    @model_validator(mode="after")
    def validate_zone_and_certificate(self) -> CloudFrontCustomDomainConfig:
        if bool(self.hosted_zone_id) != bool(self.hosted_zone_name):
            raise ValueError(
                "cloudfront.custom_domain: set both hosted_zone_id and hosted_zone_name, or neither"
            )
        if not self.certificate_arn and not self.hosted_zone_id:
            raise ValueError(
                "cloudfront.custom_domain needs a certificate: set certificate_arn "
                "(us-east-1), or a hosted zone so EdgeStack can issue a DNS-validated one"
            )
        if self.hosted_zone_name:
            zone = self.hosted_zone_name.strip().lower().rstrip(".")
            if self.domain_name != zone and not self.domain_name.endswith("." + zone):
                raise ValueError(
                    f"cloudfront.custom_domain.domain_name '{self.domain_name}' is not in "
                    f"hosted zone '{zone}'"
                )
        return self


class CloudFrontGeoConfig(BaseModel):
    """Per-environment CloudFront geographic restriction.

    Optional and OFF by default. CloudFront supports EITHER an allowlist OR a
    denylist per distribution (never both), so ``restriction_type`` selects one
    and ``countries`` lists the ISO 3166-1 alpha-2 codes it applies to.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(
        default=False,
        description="Enable a CloudFront geo restriction (default: false).",
    )
    restriction_type: str = Field(
        default="allowlist",
        pattern=r"^(allowlist|denylist)$",
        description="'allowlist' (only these countries) or 'denylist' (block these countries).",
    )
    countries: list[str] = Field(
        default_factory=list,
        description="ISO 3166-1 alpha-2 country codes (e.g. ['US', 'CA']).",
    )

    @field_validator("countries")
    @classmethod
    def validate_countries(cls, v: list[str]) -> list[str]:
        """Normalise + shape-check country codes."""
        normalised: list[str] = []
        for code in v:
            up = code.strip().upper()
            if not _COUNTRY_CODE_RE.match(up):
                raise ValueError(
                    f"country code '{code}' is invalid: use ISO 3166-1 alpha-2 "
                    "(two letters, e.g. 'US')."
                )
            normalised.append(up)
        return normalised

    @model_validator(mode="after")
    def validate_countries_present_when_enabled(self) -> CloudFrontGeoConfig:
        """A geo restriction with no countries is a configuration mistake."""
        if self.enabled and not self.countries:
            raise ValueError(
                "cloudfront.geo_restriction.enabled is true but 'countries' is empty; "
                "list at least one ISO alpha-2 country code."
            )
        return self


class CloudFrontConfigYAML(BaseModel):
    """Per-environment CloudFront edge configuration (WAF, geo, custom domain)."""

    model_config = ConfigDict(extra="forbid")

    waf: CloudFrontWafConfig = Field(default_factory=CloudFrontWafConfig)
    geo_restriction: CloudFrontGeoConfig = Field(default_factory=CloudFrontGeoConfig)
    custom_domain: CloudFrontCustomDomainConfig | None = Field(
        default=None, description="Optional custom domain for the UI distribution."
    )


class WebhooksCustomDomainConfig(BaseModel):
    """Regional custom domain for the inbound webhooks API (e.g. ``hooks.example.com``).

    The hooks API is a REGIONAL API Gateway, so its certificate lives in the
    deployment region — not us-east-1 like the CloudFront one. Pass
    ``certificate_arn``, or a hosted zone so the stack issues a DNS-validated
    certificate and creates the alias record. A domain cannot be shared with the
    CloudFront distribution: DNS points one hostname at one target.
    """

    model_config = ConfigDict(extra="forbid")

    domain_name: str = Field(..., description="Hooks hostname, e.g. hooks.example.com")
    hosted_zone_id: str | None = Field(None, description="Route 53 hosted zone id")
    hosted_zone_name: str | None = Field(None, description="Route 53 hosted zone name")
    certificate_arn: str | None = Field(
        None, description="Existing ACM certificate ARN in the deployment region"
    )

    @field_validator("domain_name")
    @classmethod
    def validate_domain_name(cls, v: str) -> str:
        v = v.strip().lower().rstrip(".")
        if not _DOMAIN_RE.match(v):
            raise ValueError(f"webhooks.custom_domain.domain_name '{v}' is not a valid domain")
        return v

    @field_validator("certificate_arn")
    @classmethod
    def validate_certificate_arn(cls, v: str | None) -> str | None:
        if not v:
            return None
        parts = _arn_parts(v, "webhooks.custom_domain.certificate_arn", "acm")
        if not parts[5].startswith("certificate/"):
            raise ValueError(f"webhooks.custom_domain.certificate_arn is not a certificate: '{v}'")
        return v

    @model_validator(mode="after")
    def validate_zone_and_certificate(self) -> WebhooksCustomDomainConfig:
        if bool(self.hosted_zone_id) != bool(self.hosted_zone_name):
            raise ValueError(
                "webhooks.custom_domain: set both hosted_zone_id and hosted_zone_name, or neither"
            )
        if not self.certificate_arn and not self.hosted_zone_id:
            raise ValueError(
                "webhooks.custom_domain needs a certificate: set certificate_arn, or a hosted "
                "zone so the stack can issue a DNS-validated one"
            )
        if self.hosted_zone_name:
            zone = self.hosted_zone_name.strip().lower().rstrip(".")
            if not self.domain_name.endswith("." + zone):
                raise ValueError(
                    f"webhooks.custom_domain.domain_name '{self.domain_name}' is not in "
                    f"hosted zone '{zone}'"
                )
        return self


#: Lambda's synchronous payload cap is 6 MB and API Gateway base64-encodes binary
#: bodies, so the largest body that can reach the ingress intact is ~4.5 MB.
_WEBHOOKS_MAX_BODY_CEILING = 4 * 1024 * 1024
_WEBHOOK_VERIFIERS = (
    "hmac",
    "standard_webhooks",
    "bearer",
    "jwt",
    "ip_allowlist",
    "url_secret",
    "jira",
    "github",
    "twelvelabs",
    "fal",
)


class WebhooksConfig(BaseModel):
    """Platform ceiling for inbound webhooks.

    Tenants configure their own settings within these bounds; nothing a tenant sets
    can exceed them. ``custom_domain`` is optional: without it, endpoint URLs use the
    execute-api URL. When omitted and ``cloudfront.custom_domain`` has a hosted zone,
    ``hooks.<app domain>`` is derived (``derive_domain_from_app``).
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=True, description="Deploy the webhooks service.")
    custom_domain: WebhooksCustomDomainConfig | None = None
    derive_domain_from_app: bool = Field(
        default=True,
        description="Use hooks.<cloudfront.custom_domain> when no custom_domain is set.",
    )
    allow_url_secret_auth: bool = Field(
        default=False,
        description="Allow tenants to opt in to URL-only (no signature) endpoints.",
    )
    allowed_verifiers: list[str] = Field(default_factory=lambda: list(_WEBHOOK_VERIFIERS))
    max_body_bytes: int = Field(default=1024 * 1024, ge=1024, le=_WEBHOOKS_MAX_BODY_CEILING)
    default_rate_per_endpoint_rps: int = Field(default=10, ge=1, le=1000)
    default_rate_per_tenant_rps: int = Field(default=100, ge=1, le=10_000)
    delivery_retention_days: int = Field(default=30, ge=1, le=365)
    stage_rate_limit_rps: int = Field(default=500, ge=1)
    stage_burst_limit: int = Field(default=1000, ge=1)
    waf_enabled: bool = Field(default=True)
    waf_rate_limit_per_5min: int = Field(
        default=6000,
        ge=100,
        description="Per-source-IP limit. Providers deliver from few IPs, so keep it high.",
    )
    # Connector endpoints (webhook-triggered ingest on live TAMS sources) draw on their own
    # buckets, never the tenant's general one, and the tenant's rate overrides do not
    # apply to them.
    connector_rate_per_endpoint_rps: int = Field(
        default=200,
        ge=1,
        le=10_000,
        description=(
            "Requests per second one connector endpoint accepts (bucket E#{endpoint}). "
            "Default 200 is the design's estimate, not a measurement: the TAMS sample "
            "deletes segments in a sequential loop at roughly 30-60 events/s per delete "
            "call, and 200 is about three times that. To be re-set to at least twice the "
            "peak measured by the live 500-segment burst (spec live-source-tams-webhooks, "
            "T17 step 8), which has not run yet."
        ),
    )
    connector_rate_per_tenant_rps: int = Field(
        default=400,
        ge=1,
        le=20_000,
        description=(
            "Requests per second all of one tenant's connector endpoints accept together "
            "(bucket TC#{tenant}). Default 400 (twice the per-endpoint default) is the "
            "design's estimate, pending the same T17 step 8 burst measurement."
        ),
    )
    connector_max_body_bytes: int = Field(
        default=65_536,
        ge=1024,
        le=_WEBHOOKS_MAX_BODY_CEILING,
        description=(
            "Body cap for a connector endpoint, applied before the body is parsed or a "
            "secret read. A TAMS delivery is a hint; its largest body (a Flow or Source "
            "document with many tags) stays well under 64 KiB."
        ),
    )

    @field_validator("allowed_verifiers")
    @classmethod
    def validate_verifiers(cls, v: list[str]) -> list[str]:
        unknown = sorted(set(v) - set(_WEBHOOK_VERIFIERS))
        if unknown:
            raise ValueError(f"webhooks.allowed_verifiers: unknown verifier(s) {unknown}")
        return v

    def platform_limits_json(self) -> str:
        """The JSON the webhooks Lambdas read as ``WEBHOOKS_PLATFORM``."""
        import json  # noqa: PLC0415

        return json.dumps(
            {
                "enabled": self.enabled,
                "allow_url_secret_auth": self.allow_url_secret_auth,
                "allowed_verifiers": sorted(self.allowed_verifiers),
                "max_body_bytes": self.max_body_bytes,
                "default_rate_per_endpoint_rps": self.default_rate_per_endpoint_rps,
                "default_rate_per_tenant_rps": self.default_rate_per_tenant_rps,
                "delivery_retention_days": self.delivery_retention_days,
                "connector_rate_per_endpoint_rps": self.connector_rate_per_endpoint_rps,
                "connector_rate_per_tenant_rps": self.connector_rate_per_tenant_rps,
                "connector_max_body_bytes": self.connector_max_body_bytes,
            },
            sort_keys=True,
        )


_NEPTUNE_SIZING_FIELDS = (
    "min_capacity_ncu",
    "max_capacity_ncu",
    "reader_count",
    "backup_retention_days",
    "deletion_protection",
    "route_reads_to_readers",
)


class McpAccessConfig(BaseModel):
    """MCP client access: the OAuth front and which client families may sign in.

    Interim component: it
    makes Cognito usable as an MCP authorization server for Claude Desktop, Claude Code
    and Amazon Quick until Cognito supports MCP client registration itself. Each enabled
    family gets its own public Cognito app client, admitted to the AgentCore Gateway.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=True, description="Deploy the OAuth front and admit MCP clients.")
    clients: list[Literal["claude", "claude-code", "quick", "chatgpt"]] = Field(
        default_factory=lambda: ["claude", "claude-code"],
        description="Client families allowed to sign in. chatgpt is designed for but not yet tested.",
    )
    vendor_cidrs: list[str] = Field(
        default_factory=lambda: ["160.79.104.0/21"],
        description=(
            "Egress ranges of hosted MCP clients (Anthropic publishes 160.79.104.0/21), exempted "
            "from the per-IP CloudFront rate rule on the MCP and OAuth paths because one vendor "
            "IP carries many users."
        ),
    )

    @field_validator("clients")
    @classmethod
    def validate_clients(cls, v: list[str]) -> list[str]:
        if len(set(v)) != len(v):
            raise ValueError("mcp_access.clients must not repeat a family")
        return v

    @field_validator("vendor_cidrs")
    @classmethod
    def validate_cidrs(cls, v: list[str]) -> list[str]:
        import ipaddress

        for c in v:
            ipaddress.ip_network(c, strict=True)
        return v


class EntityStorageConfig(BaseModel):
    """Retention and protection of the two entity tables.

    Defaults suit a disposable environment; override them wherever entity data must
    survive stack operations. They apply to ``entities-data`` and ``entities-control``.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    removal_policy: Literal["destroy", "retain", "snapshot"] = Field(
        default="destroy", description="CloudFormation removal policy for both entity tables."
    )
    deletion_protection: bool = Field(default=False, description="DynamoDB deletion protection.")
    pitr_recovery_days: int = Field(
        default=30, ge=1, le=35, description="Point-in-time recovery window in days."
    )


class EntityTrashConfig(BaseModel):
    """Entity Trash timing.

    ``purgeAt`` is fixed when an entity is trashed, so a change affects new Trash
    entries only. With ``auto_purge_enabled: false`` the sweeper and the overdue alarm
    are not deployed; the stuck-purge alarm and job resumer always are.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    auto_purge_enabled: bool = Field(default=True, description="Purge Trash entries when due.")
    retention_days: int = Field(default=30, ge=1, le=3650, description="Days kept in Trash.")
    sweep_interval_minutes: int = Field(
        default=60, ge=5, le=1440, description="How often the sweeper looks for due entries."
    )
    overdue_alarm_minutes: int = Field(
        default=120, ge=6, le=10080, description="Alarm when a due entry is this late."
    )
    stuck_alarm_minutes: int = Field(
        default=60, ge=15, le=10080, description="Alarm when a purge job stops progressing."
    )

    @model_validator(mode="after")
    def _overdue_exceeds_sweep(self) -> EntityTrashConfig:
        if self.overdue_alarm_minutes <= self.sweep_interval_minutes:
            raise ValueError(
                "entities.trash.overdue_alarm_minutes must be greater than sweep_interval_minutes"
            )
        return self


class EntityAlarmsConfig(BaseModel):
    """Entity operations alarm thresholds and the drift sample."""

    model_config = ConfigDict(extra="forbid", strict=True)

    relay_pending_age_minutes: int = Field(
        default=15,
        ge=5,
        le=1440,
        description="Alarm when Activity has been pending a sink this long.",
    )
    relay_iterator_age_minutes: int = Field(
        default=5,
        ge=1,
        le=1440,
        description="Alarm when the Activity relay is this far behind the stream.",
    )
    batch_rejected_percent: int = Field(
        default=25,
        ge=1,
        le=100,
        description="Alarm when this share of batch operations in a period is rejected.",
    )
    count_drift_sample_per_tenant: int = Field(
        default=50,
        ge=1,
        le=500,
        description="Entities per tenant the daily count-drift check compares.",
    )


class EntitiesConfig(BaseModel):
    """Entity storage, Trash and alarm settings. Optional; every field has a default."""

    model_config = ConfigDict(extra="forbid")

    storage: EntityStorageConfig = Field(default_factory=EntityStorageConfig)
    trash: EntityTrashConfig = Field(default_factory=EntityTrashConfig)
    alarms: EntityAlarmsConfig = Field(default_factory=EntityAlarmsConfig)


class NeptuneConfig(BaseModel):
    """Per-environment Neptune Serverless sizing (``neptune:`` in deploy-config.yaml).

    Pick a ``profile`` and optionally override individual fields:

    - ``dev`` (default): 1-8 NCU, writer only in one AZ, 1-day backups, no deletion
      protection.
    - ``production``: 2.5-64 NCU, one reader in a second AZ that also serves API reads,
      14-day backups, deletion protection on (and a final snapshot on stack delete).
    - ``custom``: no defaults; every sizing field must be set.

    A field set alongside ``dev`` or ``production`` overrides that profile's value, so
    ``{profile: production, max_capacity_ncu: 32}`` is production with a lower ceiling.
    Use :meth:`resolve` to get the concrete settings the cluster is built from.

    Limits are Neptune Serverless's own: minimum capacity 1-128 NCU, maximum 2.5-128
    NCU, both in 0.5 steps, minimum <= maximum, 0-15 readers, 1-35 backup days.
    """

    model_config = ConfigDict(extra="forbid")

    profile: str = Field(
        default=_NeptuneProfiles.DEFAULT,
        description="Sizing profile: dev (default), production, or custom.",
    )
    engine_version: str | None = Field(
        default=None,
        pattern=r"^\d+\.\d+\.\d+\.\d+$",
        description=(
            "Neptune engine version (e.g. '1.4.8.1'). Omit to use the version the "
            "platform pins (NeptuneGraph.DEFAULT_ENGINE_VERSION)."
        ),
    )
    min_capacity_ncu: float | None = Field(
        default=None,
        ge=_NeptuneProfiles.MIN_CAPACITY_FLOOR_NCU,
        le=_NeptuneProfiles.MAX_CAPACITY_CEILING_NCU,
        description="Minimum NCUs per instance (1-128, 0.5 steps).",
    )
    max_capacity_ncu: float | None = Field(
        default=None,
        ge=_NeptuneProfiles.MAX_CAPACITY_FLOOR_NCU,
        le=_NeptuneProfiles.MAX_CAPACITY_CEILING_NCU,
        description="Maximum NCUs per instance (2.5-128, 0.5 steps).",
    )
    reader_count: int | None = Field(
        default=None,
        ge=0,
        le=_NeptuneProfiles.MAX_READER_COUNT,
        description="Serverless reader instances besides the writer (0-15). 0 = single AZ.",
    )
    backup_retention_days: int | None = Field(
        default=None,
        ge=_NeptuneProfiles.MIN_BACKUP_RETENTION_DAYS,
        le=_NeptuneProfiles.MAX_BACKUP_RETENTION_DAYS,
        description="Automated backup retention in days (1-35).",
    )
    deletion_protection: bool | None = Field(
        default=None,
        description="Block cluster deletion and keep a final snapshot on stack delete.",
    )
    route_reads_to_readers: bool | None = Field(
        default=None,
        description="Send API and console reads to the reader endpoint (needs readers).",
    )

    @field_validator("profile")
    @classmethod
    def _known_profile(cls, v: str) -> str:
        if v not in _NeptuneProfiles.NAMES:
            raise ValueError(
                f"neptune.profile '{v}' is not one of {', '.join(_NeptuneProfiles.NAMES)}"
            )
        return v

    @field_validator("min_capacity_ncu", "max_capacity_ncu")
    @classmethod
    def _half_ncu_steps(cls, v: float | None) -> float | None:
        if v is not None and (v / _NeptuneProfiles.CAPACITY_STEP_NCU) % 1 != 0:
            raise ValueError(
                f"Neptune capacity must be a multiple of "
                f"{_NeptuneProfiles.CAPACITY_STEP_NCU} NCU, got {v}"
            )
        return v

    @model_validator(mode="after")
    def _resolvable(self) -> NeptuneConfig:
        if self.profile == _NeptuneProfiles.CUSTOM:
            missing = [f for f in _NEPTUNE_SIZING_FIELDS if getattr(self, f) is None]
            if missing:
                raise ValueError(
                    "neptune.profile 'custom' requires every sizing field; missing: "
                    + ", ".join(missing)
                )
        # Cross-field limits are checked on the resolved values, so an override that
        # clashes with the profile's other values is caught at config load rather than
        # at deploy time: {profile: dev, min_capacity_ncu: 16} exceeds dev's 8 NCU
        # ceiling, and {profile: production, reader_count: 0} leaves reads routed to a
        # reader that does not exist.
        sizing = self.resolve()
        if sizing.min_capacity_ncu > sizing.max_capacity_ncu:
            raise ValueError(
                f"neptune min_capacity_ncu ({sizing.min_capacity_ncu}) must not exceed "
                f"max_capacity_ncu ({sizing.max_capacity_ncu})"
            )
        if sizing.route_reads_to_readers and sizing.reader_count == 0:
            raise ValueError(
                "neptune route_reads_to_readers needs reader_count >= 1; set "
                "route_reads_to_readers: false or add a reader"
            )
        return self

    def resolve(self) -> _NeptuneClusterSizing:
        """Return the concrete sizing: the profile's values with any overrides applied."""
        if self.profile == _NeptuneProfiles.CUSTOM:
            base: dict = {}
        else:
            base = dict(vars(_NeptuneProfiles.BY_NAME[self.profile]))
        for name in _NEPTUNE_SIZING_FIELDS:
            value = getattr(self, name)
            if value is not None:
                base[name] = value
        return _NeptuneClusterSizing(**base)


class EnvironmentConfig(BaseModel):
    """Per-environment configuration from YAML.

    Defines the configuration for a single deployment environment,
    including AWS region and Cognito settings.

    Attributes:
        aws_region: AWS region for this environment (must be valid)
        cognito: Cognito configuration including initial user
        resource_prefix: Optional per-environment resource naming prefix.
            Overrides the top-level resource_prefix (and base-config.json)
            for this environment only.
        integrations_cmk_arn: Optional customer-managed KMS key ARN used to encrypt
            Integration Service credential secrets in this environment. Omitted or
            empty means the AWS-managed ``aws/secretsmanager`` key is used. When
            set, the Integration Service Lambdas are granted use of the key
            (narrowed to Secrets Manager via ``kms:ViaService``); the key's own
            policy must also allow this account's roles, or credential storage
            fails closed.
        config_overrides: Optional object deep-merged last over the whole merged
            configuration (see the field description).
    """

    model_config = ConfigDict(extra="forbid")

    aws_region: str = Field(..., description="AWS region")
    account_id: str | None = Field(
        None,
        description=(
            "Optional 12-digit AWS account this environment belongs to. When set, the "
            "environment is only synthesized with credentials for that account, so a "
            "`cdk deploy --all` with dev credentials can never touch a prod environment."
        ),
    )
    cognito: CognitoConfig
    resource_prefix: str | None = Field(
        None,
        description="Per-environment resource naming prefix override (2-10 lowercase alphanumeric)",
    )
    integrations_cmk_arn: str | None = Field(
        None,
        description=(
            "Optional customer-managed KMS key ARN for Integration Service "
            "credential secrets. Empty/omitted = AWS-managed key."
        ),
    )
    agents_live_check_fixtures_enabled: bool | None = Field(
        None,
        description=(
            "Build the dev-only agents live-check fixtures in this environment. "
            "Only this local file sets it; copied into agents.live_check_fixtures_enabled."
        ),
    )
    alarm_email: str | None = Field(
        None,
        description=(
            "Optional e-mail subscribed to the platform alarm topic (Q10 A). "
            "Unset = no subscription."
        ),
    )

    @field_validator("alarm_email")
    @classmethod
    def validate_alarm_email(cls, v: str | None) -> str | None:
        """Same shape check as CognitoInitialUser.email; None or empty means unset."""
        if not v:
            return None
        return CognitoInitialUser.validate_email(v)

    interface_agent_model_id: str | None = Field(
        None,
        min_length=1,
        description=(
            "Optional per-environment Bedrock model / inference profile id for the "
            "interface agent. Overrides agents.interface_agent_model_id from the file "
            "layers and default_claude_model. A bare id (for example "
            "'anthropic.claude-sonnet-5-5') is resolved to the profile that serves the "
            "deployment Region; a prefixed id ('eu.…', 'global.…') is a pin. Omitted = "
            "the file layers / default_claude_model apply."
        ),
    )
    default_claude_model: ClaudeModelName | None = Field(
        None,
        description=(
            "Default Claude model by name: 'sonnet-5.5' (the default), 'sonnet-5', "
            "'opus-5.5' or 'haiku' (the latest Haiku). Resolved per Region to the "
            "in-Region id or geographic inference profile that serves it. Copied into "
            "agents.default_claude_model."
        ),
    )
    bedrock_geography: BedrockGeography | None = Field(
        None,
        description=(
            "Override the Bedrock inference-profile geography the deployment Region "
            "would otherwise derive (us, ca, eu, apac, jp, au, in). 'global' opts in to "
            "worldwide routing, needed for a model with no profile in the Region's "
            "geography. Omitted = derived from aws_region. Copied into "
            "agents.bedrock_geography."
        ),
    )
    s3_access_logging: S3AccessLoggingConfig = Field(
        default_factory=S3AccessLoggingConfig,
        description="S3 server access logging toggle (default: enabled).",
    )
    cloudfront: CloudFrontConfigYAML = Field(
        default_factory=CloudFrontConfigYAML,
        description="CloudFront edge configuration (WAF default-on, geo restriction default-off).",
    )
    webhooks: WebhooksConfig = Field(
        default_factory=WebhooksConfig,
        description="Inbound webhooks platform ceiling and optional hooks custom domain.",
    )
    mcp_access: McpAccessConfig = Field(
        default_factory=McpAccessConfig,
        description="MCP client access (Claude Desktop, Claude Code, Amazon Quick) and the OAuth front.",
    )
    entities: EntitiesConfig = Field(
        default_factory=EntitiesConfig,
        description="Entity table retention/protection and Trash timing.",
    )
    search_telemetry: SearchTelemetryConfig = Field(
        default_factory=SearchTelemetryConfig,
        description=(
            "Retention for the search telemetry stream (default 30d rollover / 90d delete). "
            "Raise for a longer model-fine-tuning history."
        ),
    )
    neptune: NeptuneConfig = Field(
        default_factory=NeptuneConfig,
        description=(
            "Neptune Serverless sizing: profile dev (default) | production | custom, plus "
            "optional per-field overrides."
        ),
    )
    downloads: DownloadsConfig = Field(
        default_factory=DownloadsConfig,
        description=(
            "Asset downloads: zip retention (default 5 days) and tiering, presigned URL "
            "lifetime, restore defaults, job limits."
        ),
    )
    asset_versions: AssetVersionsConfig = Field(
        default_factory=AssetVersionsConfig,
        description=(
            "Asset version retention: the deploy-wide default connectors inherit "
            "(fixed 10 source versions, or match the bucket's S3 versioning)."
        ),
    )
    mediaconvert: MediaConvertConfig = Field(
        default_factory=MediaConvertConfig,
        description=(
            "MediaConvert pipeline queue: concurrent Elemental Inference feeds (default 2, "
            "the account quota floor)."
        ),
    )
    connectors: ConnectorsConfig = Field(
        default_factory=ConnectorsConfig,
        description=(
            "Connector account-level switches. outbound_identity_federation (default off) "
            "turns on AWS outbound identity federation for connector types that need it."
        ),
    )
    connector_sync: ConnectorSyncConfig = Field(
        default_factory=ConnectorSyncConfig,
        description=(
            "Connector sync: the per-sync intake reservation (default 150) and how fast "
            "the shared consumer feeds the backlog downstream."
        ),
    )
    reframe: ReframeConfig = Field(
        default_factory=ReframeConfig,
        description=(
            "Social reframing and smart crop (default on). Off removes the Reframe button, "
            "the reframe default pipelines and the MediaConvert queues."
        ),
    )
    network: NetworkConfig = Field(
        default_factory=NetworkConfig,
        description=(
            "Deploy into an existing VPC (network.existing_vpc), VPC endpoints and flow "
            "logs. Omit to let Media Lake create its own VPC."
        ),
    )
    tags: dict[str, str] | None = Field(
        None,
        description=(
            "Resource tags for this environment, applied to every CDK stack and to "
            "runtime-provisioned resources. Merged over the top-level tags and the "
            "environment config.json tags; a key set here wins."
        ),
    )
    config_overrides: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Free-form object in the merged-configuration shape (the keys of "
            "base-config.json plus the sections this file feeds, e.g. connector_sync, "
            "cloudfront_edge, neptune, network). Deep-merged over every other layer, so its "
            "keys win over the code defaults, base-config.json, the environment "
            "config.json and the blocks above; only an external deploy config wins "
            "over it. Lists replace. The merged model still "
            "validates the result, so an unknown key fails the synth. The pipeline "
            "template's ConfigOverrides parameter is written here."
        ),
    )

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        """Validate operator tags against AWS tag rules and the platform's reserved keys."""
        return _validate_tags(v)

    @field_validator("integrations_cmk_arn")
    @classmethod
    def validate_integrations_cmk_arn(cls, v: str | None) -> str | None:
        """Validate the optional CMK ARN shape.

        A malformed key ARN would otherwise surface as an opaque Secrets Manager
        failure on the first credential write, so it is rejected at config load.
        """
        return _validate_kms_key_arn(v, "integrations_cmk_arn")

    @field_validator("resource_prefix")
    @classmethod
    def validate_resource_prefix(cls, v: str | None) -> str | None:
        """Validate the optional per-environment resource prefix."""
        return _validate_resource_prefix(v)

    @field_validator("account_id", mode="before")
    @classmethod
    def validate_account_id(cls, v: object) -> str | None:
        """Accept a quoted or bare 12-digit account id (YAML may parse it as an int)."""
        if v is None or v == "":
            return None
        text = str(v).strip()
        if isinstance(v, int):
            text = text.zfill(12)
        if not _ACCOUNT_ID_RE.match(text):
            raise ValueError(f"account_id must be a 12-digit AWS account id, got '{v}'")
        return text

    @field_validator("aws_region")
    @classmethod
    def validate_region(cls, v: str) -> str:
        """Validate AWS region.

        Args:
            v: Region string to validate

        Returns:
            Validated region string

        Raises:
            ValueError: If region is not in the supported list
        """
        if v not in VALID_AWS_REGIONS:
            raise ValueError(
                f"Region '{v}' is not supported. Valid regions: {', '.join(VALID_AWS_REGIONS)}"
            )
        return v

    @model_validator(mode="after")
    def validate_private_deployment(self) -> EnvironmentConfig:
        """Reject settings that cannot hold once the UI leaves CloudFront.

        ``network.private_deployment`` replaces the distribution with an internal load
        balancer, so everything that lives on the distribution has to be off or
        absent, and the load balancer's certificate has to be regional.

        The API and the UI go private together, under the one switch: a public UI
        cannot reach a private API (CloudFront is outside the VPC), and a private UI
        cannot use a public one (found by testing, 2026-12-17: the API's CORS refuses
        the site, and the media cookies land on the API's host, not the site's).
        """
        private = self.network.private_deployment
        if not private.enabled:
            return self
        if private.certificate_region != self.aws_region:
            raise ValueError(
                "network.private_deployment.certificate_arn is in "
                f"{private.certificate_region}; a load balancer needs a certificate in "
                f"the environment's region ({self.aws_region})"
            )
        if self.cloudfront.custom_domain is not None:
            raise ValueError(
                "network.private_deployment replaces CloudFront: remove "
                "cloudfront.custom_domain and name the site with "
                "network.private_deployment.domain_name"
            )
        if self.mcp_access.enabled:
            raise ValueError(
                "network.private_deployment needs mcp_access.enabled: false. MCP clients "
                "reach /mcp and /oauth/* on the CloudFront domain, which a private "
                "deployment does not have"
            )
        return self


class DeploymentOptionsConfig(BaseModel):
    """How the CDK app is deployed (``deployment_options:`` in deploy-config.yaml).

    Global, not per environment: the stack synthesizer is chosen once, when the
    ``cdk.App`` is created and before any environment is selected.

    Attributes:
        use_cli_credentials: Synthesize every stack with
            ``CliCredentialsStackSynthesizer``. ``cdk deploy`` then publishes assets and
            runs CloudFormation with the caller's own credentials instead of assuming the
            CDK bootstrap roles (``cdk-hnb659fds-*``). Use it where an organization blocks
            those roles. The account still needs ``cdk bootstrap`` for the staging bucket
            and ECR repository, and the caller needs permission to create every resource
            Media Lake deploys. Default false.
    """

    model_config = ConfigDict(extra="forbid")

    use_cli_credentials: bool = Field(
        False,
        description="Deploy with the caller's credentials instead of the CDK bootstrap roles",
    )


class DeploymentConfigYAML(BaseModel):
    """Root deployment configuration (from deploy-config.yaml).

    The AWS account is NOT specified here; CDK uses the
    executing credentials' account at deploy time.

    Attributes:
        config_bucket: Optional S3 bucket for environment configs.
                      If omitted, local filesystem mode is used.
        resource_prefix: Optional global resource naming prefix applied to all
                        environments (overrides base-config.json). A
                        per-environment resource_prefix overrides this.
        environments: Dictionary of environment definitions.
                     Keys are environment names, values are EnvironmentConfig.
    """

    model_config = ConfigDict(extra="forbid")

    config_bucket: str | None = Field(
        None,
        description="S3 bucket for environment configs; if omitted, use local files",
    )
    resource_prefix: str | None = Field(
        None,
        description="Global resource naming prefix (2-10 lowercase alphanumeric); "
        "overrides base-config.json, overridden by per-environment resource_prefix",
    )
    environments: dict[str, EnvironmentConfig] = Field(
        ...,
        description="Environment definitions (must have unique names)",
    )
    tags: dict[str, str] | None = Field(
        None,
        description=(
            "Resource tags applied to every environment's stacks and runtime-provisioned "
            "resources. A per-environment tags block overrides individual keys."
        ),
    )
    deployment_options: DeploymentOptionsConfig = Field(
        default_factory=DeploymentOptionsConfig,
        description="How the CDK app is deployed (synthesizer choice); applies to every environment",
    )

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        """Validate operator tags against AWS tag rules and the platform's reserved keys."""
        return _validate_tags(v)

    @field_validator("resource_prefix")
    @classmethod
    def validate_resource_prefix(cls, v: str | None) -> str | None:
        """Validate the optional global resource prefix."""
        return _validate_resource_prefix(v)

    @field_validator("config_bucket")
    @classmethod
    def validate_bucket_name(cls, v: str | None) -> str | None:  # noqa: PYI041
        """Validate and normalize S3 bucket name.

        S3 bucket names must be:
        - 3-63 characters long
        - Contain only lowercase alphanumeric characters and hyphens
        - Uppercase letters are normalized to lowercase

        Args:
            v: Bucket name to validate (or None)

        Returns:
            Normalized bucket name (lowercase) or None

        Raises:
            ValueError: If bucket name is invalid
        """
        if v is None:
            return v

        if not v:
            return None

        # Normalize to lowercase
        normalized = v.lower()

        # Validate length
        if len(normalized) < 3 or len(normalized) > 63:
            raise ValueError(f"S3 bucket name must be 3-63 characters, got {len(normalized)}")

        # Validate characters
        if not all(c.isalnum() or c == "-" for c in normalized):
            raise ValueError(
                "S3 bucket name can only contain lowercase alphanumeric characters and hyphens"
            )

        # S3 bucket names cannot start or end with hyphen
        if normalized.startswith("-") or normalized.endswith("-"):
            raise ValueError("S3 bucket name cannot start or end with a hyphen")

        return normalized

    @model_validator(mode="after")
    def validate_environments(self) -> DeploymentConfigYAML:
        """Validate environment configuration.

        Ensures:
        - At least one environment is defined
        - Environment names are valid (1-4 lowercase letters)

        Returns:
            Validated DeploymentConfigYAML instance

        Raises:
            ValueError: If validation fails
        """
        if not self.environments:
            raise ValueError("At least one environment must be defined")

        # Validate environment names
        for name in self.environments:
            # Check length (1-4 characters)
            if len(name) > 4:
                raise ValueError(
                    f"Environment name '{name}' exceeds 4 characters (got {len(name)}). "
                    "Use short names like 'dev', 'stg', 'prod', 'qa', etc."
                )

            if len(name) < 1:
                raise ValueError("Environment name cannot be empty")

            # Check for lowercase letters only
            if not name.isalpha():
                raise ValueError(
                    f"Environment name '{name}' must contain only letters (a-z). "
                    "Examples: 'dev', 'stg', 'prod', 'qa', 'uat'"
                )

            if name != name.lower():
                raise ValueError(f"Environment name '{name}' must be lowercase")

        return self
