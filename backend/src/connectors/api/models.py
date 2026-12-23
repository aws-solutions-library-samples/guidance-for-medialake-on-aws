"""Pydantic models for Connectors API.

Request/response models for connector CRUD, version management,
sync operations, connectivity testing, and DLQ management.

"""

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator
from shared_utilities.models import BaseRequest, BaseResponse, InternalModel

# =============================================================================
# Version Retention Models
# =============================================================================


class VersionRetention(BaseModel):
    """How many source versions of each asset this connector's catalog keeps.

    ``inherit`` takes the deploy-wide default (``asset_versions`` in deploy config).
    ``fixed`` keeps ``maxVersions`` (current included; 0 = unlimited). ``match_s3``
    follows the bucket's S3 versioning and lifecycle; ``maxVersions`` is then the count
    kept when the lifecycle expires noncurrent versions by days only. Media Lake never
    deletes the bucket's S3 objects or object versions.
    """

    mode: Literal["inherit", "fixed", "match_s3"] = Field(default="inherit")
    maxVersions: int | None = Field(default=None, ge=0, le=1000)

    @model_validator(mode="after")
    def _fixed_needs_a_count(self) -> "VersionRetention":
        if self.mode == "fixed" and self.maxVersions is None:
            raise ValueError("versionRetention.maxVersions is required when mode is 'fixed'")
        return self


class EffectiveVersionRetention(BaseModel):
    """The retention in force, and where it came from (read-only)."""

    mode: str
    maxVersions: int
    source: str
    inherited: bool | None = None
    s3: dict | None = None
    error: str | None = None
    evaluatedAt: str | None = None


# =============================================================================
# Queue Stats Models
# =============================================================================


class QueueStats(BaseModel):
    """Last-sampled queue/DLQ depth gauges for a connector.

    Stamped on the item by the event-driven queue-stats sampler (and the
    liveness-probe floor); served here so the card paints live numbers on
    load, then stays fresh via the ``connector.queue_stats`` realtime channel.
    """

    queueDepth: int = Field(default=0, ge=0)
    sqsDlqDepth: int = Field(default=0, ge=0)
    lambdaDlqDepth: int = Field(default=0, ge=0)
    humanReviewPending: int = Field(default=0, ge=0)
    sampledAt: str | None = Field(default=None)


# =============================================================================
# Connector CRUD Models
# =============================================================================

#: A connector type's name as the version catalog keys it (``s3``).
_CONNECTOR_TYPE_PATTERN = r"^[a-z0-9][a-z0-9-]{0,62}$"


class CreateConnectorRequest(BaseRequest):
    """Request body for POST /connectors.

    ``config`` holds the type's declared settings (``domain.declaration``). It is
    validated against the declaration of the type's newest version, not here: nothing
    in this model knows a connector type.
    """

    name: str = Field(..., min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    connectorType: str = Field(..., pattern=_CONNECTOR_TYPE_PATTERN)
    config: dict[str, Any] = Field(default_factory=dict)
    #: Platform-owned version policy beside the declared settings (asset versions): how many source versions of each asset the catalog keeps, and whether a
    #: sync records an object's older S3 versions as history. Connectors with S3 storage
    #: only: the create route asks ``declaration.version_policy_refusal`` with the type's
    #: declaration, which this model does not have.
    versionRetention: VersionRetention | None = Field(default=None)
    importHistory: bool | None = Field(default=None)


class TieringSettingsPatch(BaseRequest):
    """A connector's storage-tiering settings.

    ``enabled`` opts the connector into Media Lake-managed lifecycle rules on its bucket
    (needed for colder moves); ``classes`` maps the three storage tiers to S3 classes.
    """

    enabled: bool | None = None
    classes: dict[str, str] | None = None


class TieringSettingsView(BaseResponse):
    enabled: bool = False
    classes: dict[str, str] = Field(default_factory=dict)
    #: Whether this connector can opt in at all, and why not when it cannot.
    available: bool = True
    unavailableReason: str | None = None


class UpdateConnectorRequest(BaseRequest):
    """Request body for PATCH /connectors/{id}.

    ``config`` is a JSON merge patch (RFC 7386) over the stored settings: objects merge,
    ``null`` clears a setting back to its default. The result is validated against the
    declaration of the version the connector runs.

    The storage identity and the access role are fixed at creation (the type
    declares them ``immutable_parameters``): every asset the connector registered
    names that storage, so changing it would silently re-point them. Watching other
    storage means creating another connector.
    """

    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    status: Literal["active", "inactive"] | None = Field(default=None)
    config: dict[str, Any] | None = Field(default=None)
    versionRetention: VersionRetention | None = Field(default=None)
    importHistory: bool | None = Field(default=None)
    tiering: TieringSettingsPatch | None = Field(default=None)


class DeleteConnectorRequest(BaseRequest):
    """Request body for DELETE /connectors/{id}."""

    confirm: bool = Field(default=False)
    mode: Literal["keep_assets", "orphan_assets", "archive_assets"] = Field(default="keep_assets")
    acknowledgeDlqMessages: bool = Field(default=False)
    forceDeleteLastConnector: bool = Field(default=False)
    #: Delete anyway when the worker cannot prepare for the deletion: its ``cleanup`` is
    #: skipped (``domain.force_delete``). Needs ``connectors:manage`` as well.
    force: bool = Field(default=False)


class ConnectorSummary(BaseResponse):
    """Connector summary for list responses."""

    connectorId: str
    name: str
    connectorType: str
    status: str
    statusMessage: str | None = None
    #: The type's declared settings, verbatim (``domain.declaration``).
    config: dict[str, Any] = Field(default_factory=dict)
    #: What the version the connector runs declares its worker answers.
    capabilities: list[str] = Field(default_factory=list)
    #: ``managed`` when Media Lake owns the connected system (the intake bucket): the
    #: UI shows it as platform-provided and a managed connector cannot be deleted.
    ownership: Literal["customer", "managed"] = "customer"
    #: The per-connector Worker execution role the provisioner created.
    connectorRoleArn: str | None = None
    objectCount: int = 0
    totalSize: int = 0
    deployedVersion: str | None = None
    activeSyncJobId: str | None = None
    createdAt: str
    #: Last mutation time, for the fleet card's "Last Updated".
    updatedAt: str | None = None
    # Satellite deployment fields
    deploymentRegion: str | None = None
    deploymentAccountId: str | None = None
    satelliteId: str | None = None
    satelliteMode: bool = False
    # Ingestion backlog (best-effort; None if queue unreadable)
    bufferedEventCount: int | None = None
    # Last-sampled queue/DLQ gauges (absent until the first sample lands)
    queueStats: QueueStats | None = None
    #: Whether the connector was provisioned with an ingestion queue (``sqs_queue_url``).
    #: A poll connector has none: its queue, DLQ and Human Review numbers do not exist,
    #: and the UI does not show them as zeros.
    hasQueue: bool = False
    #: Present while an integration the settings name needs a new sign-in:
    #: ``{state: "lost", integrationId, at}`` (workers/integration_authorization).
    authorization: dict[str, Any] | None = None
    #: The connector's provisioning run (``domain.provisioning``): ``state``
    #: (``running``, ``succeeded``, ``failed``), ``step`` / ``totalSteps`` / ``stepKey``,
    #: ``startedAt``, ``updatedAt`` and, once ``failed``, ``error {code, message}``.
    #: Absent on a record that never had a run.
    provisioning: dict[str, Any] | None = None
    #: The bucket Media Lake made for a connector that copies into one: ``{name, region?}``.
    #: Absent until the provisioning run has made it, and for a connector without one.
    landingBucket: dict[str, str] | None = None
    #: Where the files come from: ``{provider, bucket?, account?}``, resolved from the
    #: settings when the connector was created or changed. Absent for a type with none.
    sourceStorage: dict[str, str] | None = None
    #: When the first ``copy`` sync started. The web app shows Start copy while it is unset;
    #: a ``count`` sync never sets it.
    firstCopyStartedAt: str | None = None


class ConnectorDetail(ConnectorSummary):
    """Full connector detail response."""

    description: str | None = None
    #: Incremented by every change to the connector's configuration or state.
    configRev: int = 0
    versionRetention: VersionRetention | None = None
    effectiveVersionRetention: EffectiveVersionRetention | None = None
    importHistory: bool = False
    versionDeployedAt: str | None = None
    healthCheck: dict | None = None
    createdBy: str
    #: The declaration of the version the connector runs (the type's newest while it is
    #: still provisioning): the edit form renders and validates against it.
    declaration: dict[str, Any] = Field(default_factory=dict)
    #: Whether the worker has ever recorded an Asset Service circuit-breaker state
    #: (``BREAKER#ASSET_SERVICE``). Without one there is no breaker to show.
    hasBreaker: bool = False
    #: A webhook-mode connector's store webhook: ``state`` (``activating``,
    #: ``activation_failed``, ``active``, ``repairing``, ``degraded``, ``deactivating``),
    #: ``lastError``, ``requestedAt``, ``endpointUrl``, ``lastDeliveryAt``, ``paused``.
    #: Absent for a connector that never asked for webhook mode.
    webhook: dict[str, Any] | None = None
    #: Storage tiering: the opt-in, the tier mapping and
    #: whether the opt-in is available on this connector.
    tiering: TieringSettingsView | None = None


# =============================================================================
# Connectivity Test Models
# =============================================================================


class ConnectivityTestResult(BaseResponse):
    """Result of connector connectivity test."""

    canAssumeRole: bool | None = None
    canListBucket: bool = False
    canReadObjects: bool = False
    eventBridgeConfigured: bool = False
    # Derived overall verdict — the hard gate: a connector may only activate when passed.
    passed: bool = False
    errors: list[dict[str, str]] = Field(default_factory=list)


# =============================================================================
# Sync Models
# =============================================================================


class SyncHistoryEntry(BaseResponse):
    """Sync history entry."""

    syncId: str
    # ``source``: one watched source of a connector whose worker runs its own sync.
    type: Literal["incremental", "full", "manual", "source"]
    status: Literal["running", "completed", "failed", "cancelled"]
    startedAt: str
    completedAt: str | None = None
    stats: dict[str, int] = Field(default_factory=dict)
    triggeredBy: str
    # Denormalized at trigger time (ctx.email); absent on older rows and on
    # system/scheduled syncs — readers fall back to the actor id.
    triggeredByEmail: str | None = None
    #: ``count`` or ``copy``; absent on rows written before sync modes.
    mode: Literal["count", "copy"] | None = None


class SyncJobStatus(BaseResponse):
    """Sync job status response."""

    jobId: str
    connectorId: str
    status: Literal["pending", "discovering", "processing", "completed", "failed", "cancelled"]
    statusMessage: str | None = None
    progressPct: float = 0.0
    stats: dict[str, int] = Field(default_factory=dict)
    createdAt: str
    updatedAt: str | None = None


# =============================================================================
# DLQ Models
# =============================================================================


class DlqSummary(BaseResponse):
    """DLQ summary for a connector."""

    sqsDlqDepth: int = 0
    lambdaDlqDepth: int = 0
    humanReviewPending: int = 0
    #: Pinned alias. BaseResponse's ``alias_generator=to_camel`` rewrites this
    #: field to ``last24Hfailed`` (it re-cases the digit boundary), so the wire
    #: key silently stopped matching the documented ``last24hFailed`` contract
    #: the UI reads — the "Last 24h Failed" card always rendered 0. Every other
    #: field in this module is unaffected: this is the only one whose name
    #: contains a digit adjacent to a letter.
    last24hFailed: int = Field(
        default=0,
        alias="last24hFailed",
        serialization_alias="last24hFailed",
        validation_alias="last24hFailed",
    )
    #: Canonical health band. Replaces a ``green|yellow|red`` triple that could not be
    #: compared with any other surface's health and had no way to say "unknown".
    #: Defaults to ``unknown``, not ``healthy`` — an unpopulated summary is an absence
    #: of evidence, and the old ``"green"`` default reported it as good news.
    band: Literal["healthy", "unknown", "degraded", "error"] = "unknown"


# =============================================================================
# Metrics Models (CloudWatch time-series)
# =============================================================================


class MetricDatapoint(BaseModel):
    """A single time-series point: ISO-8601 timestamp + value."""

    t: str
    v: float


class MetricSeries(BaseModel):
    """A named logical metric series (e.g. queue backlog over time)."""

    metric: str
    label: str
    unit: str
    #: Whether the connector's Overview chart plots this series. The backend decides from
    #: what was provisioned and the connector's capabilities; the page never asks the type.
    overview: bool = False
    datapoints: list[MetricDatapoint] = Field(default_factory=list)


class ConnectorMetricBreakdown(BaseModel):
    """Per-connector series within an aggregate metrics response."""

    connectorId: str
    connectorName: str
    series: list[MetricSeries] = Field(default_factory=list)


class ConnectorMetricsResponse(BaseResponse):
    """Time-series metrics for a single connector."""

    connectorId: str
    window: str
    period: int
    startTime: str
    endTime: str
    series: list[MetricSeries] = Field(default_factory=list)


class AggregateMetricsResponse(BaseResponse):
    """Aggregate metrics across all of a tenant's connectors + per-connector breakdown."""

    window: str
    period: int
    startTime: str
    endTime: str
    series: list[MetricSeries] = Field(default_factory=list)
    connectors: list[ConnectorMetricBreakdown] = Field(default_factory=list)


class DlqEvent(BaseResponse):
    """DLQ event detail."""

    eventId: str
    connectorId: str
    connectorName: str | None = None
    timestamp: str
    s3ObjectKey: str | None = None
    failureType: str
    attemptCount: int = 0
    severity: Literal["CRITICAL", "HIGH", "MEDIUM", "LOW"] = "MEDIUM"
    source: Literal["SQS_DLQ", "LAMBDA_DLQ", "HUMAN_REVIEW"]
    lastError: dict | None = None


class ReplayRequest(BaseRequest):
    """Request to replay a DLQ event."""

    eventId: str = Field(..., description="Event ID to replay")


class BatchReplayRequest(BaseRequest):
    """Request to replay multiple DLQ events."""

    eventIds: list[str] = Field(..., min_length=1, max_length=100)


class BatchDiscardRequest(BaseRequest):
    """Request to discard multiple DLQ events."""

    eventIds: list[str] = Field(..., min_length=1, max_length=100)
    reason: str = Field(..., min_length=1, max_length=500)


class DiscardRequest(BaseRequest):
    """Request to discard a single DLQ / Human Review event with an audited reason."""

    reason: str = Field(..., min_length=1, max_length=500)


class ModifyReplayRequest(BaseRequest):
    """Modify-a-failed-message-and-replay: classification and/or dedup override."""

    classificationOverride: dict | None = Field(
        default=None, description="Three-axis override: mediaType/format/grouping/groupKey"
    )
    dedupOverride: dict | None = Field(default=None, description="Dedup override: {strategy}")
    reason: str | None = Field(default=None, max_length=500)


class ManagePrefixRequest(BaseRequest):
    """Add or remove a pattern in the connector's key filter from the Explorer.

    ``list`` names which of the filter's two lists (``prefixFilter.include`` /
    ``prefixFilter.exclude``) the pattern goes in or comes out of.
    """

    action: Literal["add", "remove"]
    prefix: str = Field(..., min_length=1, max_length=1024)
    list: Literal["include", "exclude"] = Field(default="include")


class CreateFolderRequest(BaseRequest):
    """Create a folder (zero-byte placeholder) from the Explorer."""

    prefix: str = Field(..., min_length=1, max_length=1024)


class BulkActionRequest(BaseRequest):
    """Bulk replay/discard at scale.

    Target items by explicit ``eventIds`` OR by ``filter`` (select-all-matching, resolved
    server-side). ``dryRun`` returns only the pre-flight eligibility count.
    """

    action: Literal["replay", "discard"]
    filter: dict | None = None
    eventIds: list[str] | None = None
    sinceIso: str | None = None
    reason: str | None = Field(default=None, max_length=500)
    dryRun: bool = False


# =============================================================================
# Version Models (existing, kept for compatibility)
# =============================================================================


class CurrentVersion(BaseResponse):
    """Current deployed version information."""

    version: str = Field(..., description="Full version string (e.g., 's3#1.2.3')")
    deployedAt: str = Field(..., description="ISO timestamp of deployment")
    major: int = Field(..., description="Major version number")


class AvailableVersion(BaseResponse):
    """Available version information from catalog."""

    version: str = Field(..., description="Full version string (e.g., 's3#1.3.0')")
    releaseDate: str = Field(..., description="ISO timestamp of release")
    major: int = Field(..., description="Major version number")
    breaking: bool = Field(..., description="Whether this is a breaking change")


class PreviousVersionEntry(BaseResponse):
    """A retained previously-deployed version (rollback history)."""

    version: str = Field(..., description="Full version string previously deployed")
    deployedAt: str = Field(..., description="ISO timestamp it was deployed")
    deployedBy: str = Field(..., description="Actor who deployed it")


class VersionStatusResponse(BaseResponse):
    """Response for GET /connectors/{id}/version-status."""

    current: CurrentVersion
    available: AvailableVersion
    canUpgrade: bool
    breakingChange: bool
    previousVersions: list[PreviousVersionEntry] = Field(
        default_factory=list, description="Retained rollback history (most-recent first)"
    )


class UpgradeRequest(BaseRequest):
    """Request body for POST /connectors/{id}/upgrade."""

    targetVersion: str | None = Field(
        default=None,
        description="Target version to upgrade to (defaults to latest). Accepts '1.1.0' or 's3#1.1.0'.",
    )


class UpgradeResponse(BaseResponse):
    """Response for POST /connectors/{id}/upgrade."""

    connectorId: str
    previousVersion: str
    newVersion: str
    upgradeInitiatedAt: str


class RollbackResponse(BaseResponse):
    """Response for POST /connectors/{id}/rollback."""

    connectorId: str
    previousVersion: str
    newVersion: str
    rollbackInitiatedAt: str


class PreviousVersion(InternalModel):
    """Previous version entry in connector history (internal storage shape)."""

    version: str
    deployed_at: str
    deployed_by: str


class VersionCatalogEntry(InternalModel):
    """Version catalog entry from DynamoDB (internal storage shape).

    The API response shape for version status lives in ``AvailableVersion`` /
    ``CurrentVersion`` which inherit from ``BaseResponse`` and are mapped
    from this model at the handler layer.
    """

    connector_type: str
    version: str
    release_date: str
    status: Literal["available", "deprecated"]
    s3_location: str
    s3_bucket: str
    s3_key: str
    s3_hash: str
    source_hash: str = ""
    template: dict = Field(default_factory=dict)
    breaking: bool = False
    deployment_count: int = 0
    release_notes: str = ""
    #: One release vocabulary: feature | fix | dependency-bump | breaking, from release.yaml.
    change_kind: str = ""
    #: When the artifact was built — governance, distinct from release_date (provenance).
    build_date: str = ""


class ConnectorTypeEntry(BaseResponse):
    """One connector type this deployment can create (``GET /connectors/catalog``).

    Read from the newest available catalog version of the type, so the wizard's tiles
    are the catalog's content rather than a list in the frontend.
    """

    connectorType: str
    version: str
    #: The package name (``template.name``).
    name: str = ""
    #: What the wizard shows for the type (``template.display_name``, else the name).
    #: The catalog is the only source of a type's label: the frontend keeps no list.
    displayName: str = ""
    description: str = ""
    releaseDate: str = ""
    #: Whether the type declares its settings (``domain.declaration``). A type that does
    #: not predates the declared model; the fields below are then empty.
    declared: bool = False
    #: The connector's settings, in the platform's parameter language.
    parameters: list[dict[str, Any]] = Field(default_factory=list)
    #: The settings each selected source carries.
    sourceParameters: list[dict[str, Any]] = Field(default_factory=list)
    #: What the type's worker answers: browse, notify, poll, sync, read_range, upload.
    capabilities: list[str] = Field(default_factory=list)
    #: Top-level settings fixed when a connector of this type is created.
    immutableParameters: list[str] = Field(default_factory=list)
    #: JSON Schemas generated from the two parameter lists — what the service validates.
    configSchema: dict[str, Any] | None = None
    sourceConfigSchema: dict[str, Any] | None = None
    #: The declared defaults applied to nothing: what the service fills in.
    defaults: dict[str, Any] = Field(default_factory=dict)
    sourceDefaults: dict[str, Any] = Field(default_factory=dict)
    #: The published worker that registers a copying type's files in a bucket Media Lake
    #: makes for each connector (``{ingest: {connector, version}}``); else absent.
    landingBucket: dict[str, Any] | None = None
    #: Where the type's files come from (``{provider, bucket?, account?}``); else absent.
    sourceStorage: dict[str, Any] | None = None
    #: The customer-side setup the type needs before a connector works; else absent.
    setup: dict[str, Any] | None = None


class ConnectorTypeCatalogResponse(BaseResponse):
    """``GET /connectors/catalog``."""

    items: list[ConnectorTypeEntry] = Field(default_factory=list)


class PublishVersionRequest(BaseRequest):
    """POST /connectors/versions — a Platform Administrator publishes a Worker version.

    ``version`` is the bare semver (X.Y.Z); the catalog id is ``{connectorType}#{version}``.
    The artifact reference (s3Bucket/s3Key) is immutable once published.
    """

    connectorType: str = "s3"
    version: str
    releaseNotes: str = ""
    breaking: bool = False
    #: The release day, YYYY-MM-DD. Required: an ad-hoc publish is still a release,
    #: and stamping the clock here is the fabrication this contract removes.
    releasedAt: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    changeKind: str = Field(default="feature", pattern=r"^(feature|fix|dependency-bump|breaking)$")
    s3Bucket: str
    s3Key: str | None = None
    s3Hash: str = ""
    s3Location: str | None = None
    template: dict = Field(default_factory=dict)


class PublishedVersionResponse(BaseResponse):
    """Response for POST /connectors/versions."""

    connectorType: str
    version: str
    versionId: str
    breaking: bool
    releaseDate: str
    status: str
