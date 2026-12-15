"""Runtime-table entities.

One :class:`InternalModel` per item kind. Each item kind has its own closed status set
(:mod:`.enums`), and a ``failed`` status always carries an ``error_code``. Keys,
GSI attributes and the DynamoDB encoding belong to the infra adapter
(``infra/runtime_table.py``); these classes carry only business fields, in snake_case.

Pure Python: no AWS, no I/O.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from pydantic import Field, model_validator

from shared_utilities.models import InternalModel

from ..drivers.base import ImageKey
from .clock import UtcDateTime, parse_duration
from .enums import (
    ArtifactReplicaStatus,
    ArtifactSetStatus,
    DeploymentRole,
    DeploymentStatus,
    ImageBuildStatus,
    ItemKind,
    LocationKind,
    LocationStatus,
    ModelStatus,
    OnPartialFailure,
    PlanStatus,
    PreviewOperation,
    PreviewStatus,
    RolloutOperation,
    RolloutStatus,
    SatelliteAttachment,
    VersionStatus,
)
from .identity import is_ulid, parse_source_key, provider_model_id
from .placement import (
    AbortThresholds,
    ImageKeyStr,
    PlacementMember,
    PlacementPolicy,
    parse_image_key,
)

__all__ = [
    "HOME_LOCATION_ID",
    "PLAN_TTL",
    "PREVIEW_RETENTION",
    "PREVIEW_TTL",
    "ArtifactBundle",
    "ArtifactReplica",
    "ArtifactSet",
    "BundleBuildReceipt",
    "Deployment",
    "DeploymentUniqueness",
    "EvaluationSnapshot",
    "FileReceipt",
    "IdempotencyRecord",
    "ImageBuild",
    "ImageBuildReceipt",
    "Location",
    "LocationDriver",
    "MemberEvaluation",
    "Model",
    "ModelLock",
    "Plan",
    "PlacementPreview",
    "RegistryRef",
    "ReplicaImage",
    "Residency",
    "Rollout",
    "RolloutWave",
    "SatelliteRef",
    "SourceUniqueness",
    "StreamSequence",
    "Version",
    "rollout_deadline_at",
]

HOME_LOCATION_ID = "home"
#: Semantic expiry of a placement preview.
PREVIEW_TTL = timedelta(hours=1)
#: How long DynamoDB keeps an expired preview, so its refusal stays deterministic.
PREVIEW_RETENTION = timedelta(days=7)
#: An unconfirmed placement plan expires after this.
PLAN_TTL = timedelta(days=7)


def _ulid(value: str, what: str) -> str:
    if not is_ulid(value):
        raise ValueError(f"{what} {value!r} is not a ULID")
    return value


class _Item(InternalModel):
    """Fields every item carries."""

    status_reason: str | None = None
    error_code: str | None = None
    installed_by: str | None = None
    installed_at: UtcDateTime | None = None
    updated_at: UtcDateTime | None = None

    def _require_error_on_failed(self, status: object) -> None:
        if str(status) == "failed" and not self.error_code:
            raise ValueError(f"{type(self).__name__} status failed needs an error_code")


class RegistryRef(InternalModel):
    """``{locationId, registry: home|target-local, keys[]}``."""

    location_id: str
    registry: str = Field(pattern=r"^(home|target-local)$")
    keys: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Model, Version
# ---------------------------------------------------------------------------


class Model(_Item):
    """``PK = MODEL#<installationId>, SK = MODEL``. Owns no physical resource."""

    installation_id: str
    source_key: str
    provider_model_id: str
    canonical_model_id: str
    #: ``source.repo`` for a Hub import; the package ``model_id`` for a built-in package.
    source_repo: str
    variant: str
    display_slug: str
    desired_version: str
    placement: PlacementPolicy
    aggregate_status: ModelStatus = ModelStatus.INSTALLING
    #: Optimistic lock; rotated by every state transition that checks it.
    version_token: str
    descriptor: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _identity(self) -> Model:
        _ulid(self.installation_id, "installation_id")
        _, ident, variant = parse_source_key(self.source_key)
        if ident != self.source_repo or variant != self.variant:
            raise ValueError("source_repo and variant must match the sourceKey")
        if self.provider_model_id != provider_model_id(self.source_key):
            raise ValueError("provider_model_id must be derived from the sourceKey")
        return self

    @property
    def status(self) -> ModelStatus:
        return self.aggregate_status


class Version(_Item):
    """``SK = VERSION#<version>``: package semver or full HF commit."""

    installation_id: str
    version: str = Field(min_length=1)
    source_commit: str | None = None
    trust: str | None = None
    trust_evidence: dict[str, Any] = Field(default_factory=dict)
    license: str | None = None
    #: The package's validated driver ``config`` for this version, by driver ID. An
    #: upgrade provisions from the target version's entry and moves it onto the
    #: Deployment's ``driver_config`` when it applies.
    driver_configs: dict[str, dict[str, Any]] = Field(default_factory=dict)
    status: VersionStatus = VersionStatus.AVAILABLE
    #: Bound into previews and plans; bumped on every change.
    record_version: int = Field(default=1, ge=1)


# ---------------------------------------------------------------------------
# Artifacts
# ---------------------------------------------------------------------------


class FileReceipt(InternalModel):
    """One staged file as the finalizer confirmed it in S3.

    ``sha256`` is the locally verified full-file digest. ``stored_checksum`` is what S3
    stores: for a one-part object it is the base64 of that same digest; for a multipart
    object it is S3's composite ``<b64>-<parts>`` (never compared to ``sha256``), so the
    receipt records ``part_count`` and the composite and a skip check compares the
    complete receipt with ``HeadObject``/``GetObjectAttributes``.
    """

    path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size: int = Field(ge=0)
    s3_version_id: str | None = None
    part_count: int = Field(default=1, ge=1)
    stored_checksum: str | None = None


class BundleBuildReceipt(InternalModel):
    """Which staging build produced the bundle, verified by the finalizer."""

    run_id: str
    build_arn: str
    built_at: UtcDateTime


class ArtifactBundle(InternalModel):
    """The one driver-neutral bundle of an ArtifactSet.

    ``bundle_digest`` is ``""`` until staging finalizes; then ``bundle_prefix`` is the
    content-addressed root ``models/<iid>/<version>/bundles/sha256/<bundleDigest>/``.
    """

    bundle_digest: str
    bundle_prefix: str
    files: list[FileReceipt] = Field(default_factory=list)
    #: The S3 version of ``_bundle.json`` beside the files (the startup trust anchor).
    manifest_version_id: str | None = None
    build_receipt: BundleBuildReceipt | None = None


class ImageBuildReceipt(InternalModel):
    """``{sourceHash, imageDigest, imageUri, buildArn, builtAt}`` for one image key."""

    source_hash: str
    image_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    image_uri: str
    tag: str | None = None
    build_arn: str | None = None
    built_at: UtcDateTime


class ImageBuild(InternalModel):
    """One ``images{"<imageContract>#<architecture>"}`` entry; added only on need."""

    source_hash: str
    image_digest: str | None = None
    image_uri: str | None = None
    build_receipt: ImageBuildReceipt | None = None
    status: ImageBuildStatus = ImageBuildStatus.QUEUED


class ArtifactSet(_Item):
    """``SK = ARTSET#<version>#<profile>``: one bundle plus image builds per image key."""

    installation_id: str
    version: str
    profile: str
    bundle: ArtifactBundle
    images: dict[str, ImageBuild] = Field(default_factory=dict)
    status: ArtifactSetStatus = ArtifactSetStatus.QUEUED
    deadline_at: UtcDateTime | None = None
    registry_refs: list[RegistryRef] = Field(default_factory=list)
    #: An earlier installation of the same source and version whose bundle and images this
    #: set may adopt when its receipts still hold, instead of staging the weights again.
    reuse_from: str | None = None

    @model_validator(mode="after")
    def _check(self) -> ArtifactSet:
        self._require_error_on_failed(self.status)
        for key in self.images:
            parse_image_key(key)
        return self


class ReplicaImage(InternalModel):
    ref: str  # repo@digest in the location's registry
    verified_at: UtcDateTime | None = None


class ArtifactReplica(_Item):
    """``SK = REPLICA#<version>#<profile>#<locationId>``. Schema only for now.

    There is never a replica for ``home``: the ArtifactSet is the home copy.
    """

    installation_id: str
    version: str
    profile: str
    location_id: str
    bucket: str
    prefix: str
    object_versions: dict[str, dict[str, str]] = Field(default_factory=dict)
    images: dict[str, ReplicaImage] = Field(default_factory=dict)
    verification_receipt: dict[str, Any] | None = None
    status: ArtifactReplicaStatus = ArtifactReplicaStatus.PENDING
    deadline_at: UtcDateTime | None = None
    registry_refs: list[RegistryRef] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> ArtifactReplica:
        self._require_error_on_failed(self.status)
        if self.location_id == HOME_LOCATION_ID:
            raise ValueError("home has no ArtifactReplica")
        return self


# ---------------------------------------------------------------------------
# Deployment and the uniqueness items
# ---------------------------------------------------------------------------


class Deployment(_Item):
    """``SK = DEPLOYMENT#<deploymentId>``: one per Model, location, profile and driver.

    A ``removed`` Deployment stays as a tombstone that keeps its ``physical_names`` and
    ``registry_refs`` for audit.
    """

    installation_id: str
    deployment_id: str
    location_id: str
    profile: str
    driver_id: str
    driver_version: str
    image_key: ImageKeyStr
    driver_config: dict[str, Any] = Field(default_factory=dict)
    current_version: str | None = None
    desired_version: str
    role: DeploymentRole = DeploymentRole.ACTIVE
    priority: int = 0
    weight: int = 1
    wave: str | None = None
    status: DeploymentStatus = DeploymentStatus.QUEUED
    #: When the Deployment entered ``status`` (same-status writes keep it); the age alarms
    #: (``failed`` > 1 h, ``waiting_for_capacity`` > 6 h) read it.
    status_since: UtcDateTime | None = None
    deadline_at: UtcDateTime | None = None
    physical_names: dict[str, str] = Field(default_factory=dict)
    target_descriptor: dict[str, Any] | None = None
    registry_refs: list[RegistryRef] = Field(default_factory=list)
    scaling: dict[str, Any] = Field(default_factory=dict)
    alarms: dict[str, Any] = Field(default_factory=dict)
    #: The Rollout that created it; a deadline cleanup touches only its own.
    created_by_rollout_id: str | None = None
    #: Insufficient-capacity retries so far; sets the next backoff.
    capacity_attempts: int = Field(default=0, ge=0)
    #: Registry rows an upgrade left behind (``RegistryRow`` dumps), deleted through the
    #: driver's cleanup adapter once ``deferred_cleanup_after`` passes.
    deferred_cleanup: list[dict[str, Any]] = Field(default_factory=list)
    deferred_cleanup_after: UtcDateTime | None = None
    # Tombstone fields
    removed_at: UtcDateTime | None = None
    removed_by: str | None = None

    @model_validator(mode="after")
    def _check(self) -> Deployment:
        _ulid(self.installation_id, "installation_id")
        _ulid(self.deployment_id, "deployment_id")
        self._require_error_on_failed(self.status)
        if self.status == DeploymentStatus.REMOVED and self.removed_at is None:
            raise ValueError("a removed Deployment is a tombstone with removed_at")
        return self

    @property
    def image(self) -> ImageKey:
        contract, arch = self.image_key.split("#", 1)
        return ImageKey(contract=contract, architecture=arch)  # type: ignore[arg-type]

    @property
    def is_live(self) -> bool:
        """Holds (or may still hold) resources: anything but a ``removed`` tombstone."""
        return self.status != DeploymentStatus.REMOVED

    @property
    def endpoint_name(self) -> str | None:
        """The serving resource's name, the ``endpoint-index`` key.

        The SageMaker endpoint for ``sagemaker-async``, the function for
        ``lambda-container``: the orphan report and endpoint events look a
        Deployment up by it.
        """
        return self.physical_names.get("endpointName") or self.physical_names.get("functionName")


class DeploymentUniqueness(InternalModel):
    """``PK = DEPLOYKEY#<sha256(installationId, locationId, profile, driverId)>``."""

    deploy_key: str
    installation_id: str
    location_id: str
    profile: str
    driver_id: str
    deployment_id: str


class SourceUniqueness(InternalModel):
    """``PK = SOURCE#<sha256(sourceKey)>, SK = INSTALLATION``."""

    source_key: str
    installation_id: str


# ---------------------------------------------------------------------------
# Plans, previews, rollouts
# ---------------------------------------------------------------------------


class EvaluationSnapshot(InternalModel):
    """The versions a plan or preview read; any change makes it stale."""

    version_token: str | None = None
    policy_version: int | None = None
    #: ``{"VERSION#<v>": n, "LOCATION#<id>": n}`` — record versions it read.
    record_versions: dict[str, int] = Field(default_factory=dict)


class Plan(_Item):
    """``SK = PLAN#<planId>``: a pending ``followLocationSet`` diff."""

    installation_id: str
    plan_id: str
    add: list[PlacementMember] = Field(default_factory=list)
    remove: list[str] = Field(default_factory=list)  # deployment IDs
    upgrade: list[str] = Field(default_factory=list)  # deployment IDs
    cost: dict[str, Any] = Field(default_factory=dict)
    residency: dict[str, Any] = Field(default_factory=dict)
    evaluation_snapshot: EvaluationSnapshot
    created_at: UtcDateTime
    expires_at: UtcDateTime
    status: PlanStatus = PlanStatus.PENDING
    #: The re-resolved policy the plan applies (members frozen at evaluation).
    placement: PlacementPolicy | None = None
    #: What changed in the location set (for example ``location loc-b enabled``).
    reason: str | None = None
    #: The ``Idempotency-Key`` of the confirm that applied it.
    applied_by: str | None = None

    def status_at(self, now: datetime) -> PlanStatus:
        """``pending`` past ``expires_at`` reads as ``expired`` (derived; no writer)."""
        if self.status == PlanStatus.PENDING and now >= self.expires_at:
            return PlanStatus.EXPIRED
        return self.status

    @model_validator(mode="after")
    def _check(self) -> Plan:
        _ulid(self.plan_id, "plan_id")
        return self


class MemberEvaluation(InternalModel):
    """One resolved member's evaluation on a preview: ``validate``, quota, cost, latency."""

    member: PlacementMember
    accepted: bool
    refusal_code: str | None = None
    message: str | None = None
    estimates: dict[str, Any] = Field(default_factory=dict)
    #: Preview warnings this member raises (``POOL_TYPE_DROPPED:<instance type>``).
    warnings: list[str] = Field(default_factory=list)


class PlacementPreview(InternalModel):
    """``PK = PREVIEW#<previewId>, SK = PREVIEW``: immutable apart from consumption."""

    preview_id: str
    operation: PreviewOperation
    installation_id: str | None = None
    source_key: str | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    snapshot: EvaluationSnapshot = Field(default_factory=EvaluationSnapshot)
    #: The selector resolution frozen at preview time.
    resolved_members: list[PlacementMember] = Field(default_factory=list)
    resolved_at: UtcDateTime | None = None
    placement: PlacementPolicy | None = None
    member_results: list[MemberEvaluation] = Field(default_factory=list)
    #: Estimate totals over the members (``projected_per_month_usd`` or ``unpriced``).
    totals: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    refusal_code: str | None = None
    refusal_message: str | None = None
    status: PreviewStatus
    consumed_by: str | None = None  # the consuming Idempotency-Key
    consumed_at: UtcDateTime | None = None
    created_at: UtcDateTime
    expires_at: UtcDateTime
    #: DynamoDB TTL (epoch seconds) = ``expires_at`` + 7 days.
    ttl: int

    @model_validator(mode="after")
    def _check(self) -> PlacementPreview:
        _ulid(self.preview_id, "preview_id")
        if self.status == PreviewStatus.EXPIRED:
            raise ValueError("expired is derived at read time and never stored")
        if (self.status == PreviewStatus.REFUSED) != (self.refusal_code is not None):
            raise ValueError("a refused preview, and only a refused one, has a refusal_code")
        if self.expires_at != self.created_at + PREVIEW_TTL:
            raise ValueError("expires_at is created_at + 1h")
        if self.ttl != int((self.expires_at + PREVIEW_RETENTION).timestamp()):
            raise ValueError("ttl is expires_at + 7 days")
        return self

    def status_at(self, now: datetime) -> PreviewStatus:
        """``expired`` from ``expires_at`` on, unless already consumed or refused."""
        if self.status == PreviewStatus.APPLICABLE and now >= self.expires_at:
            return PreviewStatus.EXPIRED
        return self.status


class RolloutWave(InternalModel):
    name: str
    members: list[str]  # resolved location IDs
    bake: str | None = None
    deadline: str
    started_at: UtcDateTime | None = None
    #: When every member of the wave was ready and the bake time began (``baking``).
    bake_started_at: UtcDateTime | None = None
    state: str = Field(default="pending", pattern=r"^(pending|running|baking|done|aborted)$")


class Rollout(_Item):
    """``SK = ROLLOUT#<rolloutId>``. Open: running … rollback_failed."""

    installation_id: str
    rollout_id: str
    operation: RolloutOperation
    preview_id: str | None = None
    plan_id: str | None = None
    #: For an upgrade: the version a rollback returns to (delete-version guard).
    from_version: str | None = None
    to_version: str | None = None
    waves: list[RolloutWave] = Field(min_length=1)
    current_wave: int = Field(default=0, ge=0)
    plan_deadline: str = "PT8H"
    started_at: UtcDateTime
    abort: AbortThresholds = Field(default_factory=AbortThresholds)
    observed_metrics: dict[str, Any] = Field(default_factory=dict)
    on_partial_failure: OnPartialFailure = OnPartialFailure.KEEP_SUCCESSFUL
    status: RolloutStatus = RolloutStatus.RUNNING
    deadline_at: UtcDateTime | None = None
    #: ``placement``: the Deployments removed once every added member is ready.
    remove_deployment_ids: list[str] = Field(default_factory=list)
    #: ``placement``: the policy an abort restores (with the ready adds under keep-successful).
    previous_placement: PlacementPolicy | None = None

    @model_validator(mode="after")
    def _check(self) -> Rollout:
        _ulid(self.rollout_id, "rollout_id")
        if (self.preview_id is None) == (self.plan_id is None):
            raise ValueError("a Rollout is created from exactly one preview or plan")
        if self.current_wave >= len(self.waves):
            raise ValueError("current_wave is out of range")
        no_deadline = not self.status.is_open or self.status == RolloutStatus.ROLLBACK_FAILED
        if no_deadline and self.deadline_at is not None:
            raise ValueError(f"a {self.status} Rollout carries no deadline_at (§7.1)")
        if (
            self.status in (RolloutStatus.RUNNING, RolloutStatus.BAKING)
            and self.deadline_at is None
        ):
            raise ValueError(f"a {self.status} Rollout carries a deadline_at (§9.5)")
        return self

    @property
    def is_open(self) -> bool:
        return self.status.is_open


def rollout_deadline_at(
    rollout: Rollout, *, state_bound: datetime | None = None
) -> datetime | None:
    """The ``deadlineAt`` rule.

    * ``running``/``baking``: the earlier of the current wave's deadline (from its start)
      and the absolute ``planDeadline`` (from ``started_at``); recompute when a wave starts.
      ``baking`` also stops at the bake's end, when the next wave starts.
    * ``aborting``/``rolling_back``: the bound set on entry to that state; the caller
      computes it from the member steps still running and passes ``state_bound``.
    * ``rollback_failed`` and closed states: ``None``.
    """
    if rollout.status in (RolloutStatus.RUNNING, RolloutStatus.BAKING):
        plan_end = rollout.started_at + parse_duration(rollout.plan_deadline)
        wave = rollout.waves[rollout.current_wave]
        wave_start = wave.started_at or rollout.started_at
        end = min(wave_start + parse_duration(wave.deadline), plan_end)
        if rollout.status == RolloutStatus.BAKING and wave.bake and wave.bake_started_at:
            # The reconcile job wakes at the bake's end and starts the next wave.
            end = min(end, wave.bake_started_at + parse_duration(wave.bake))
        return end
    if rollout.status in (RolloutStatus.ABORTING, RolloutStatus.ROLLING_BACK):
        if state_bound is None:
            raise ValueError(f"{rollout.status} needs the state bound set on entry (§9.5)")
        return state_bound
    return None


# ---------------------------------------------------------------------------
# Location, status stream, request token, lock
# ---------------------------------------------------------------------------


class SatelliteRef(InternalModel):
    tenant_id: str
    satellite_id: str

    @property
    def ref(self) -> str:
        return f"{self.tenant_id}#{self.satellite_id}"


class LocationDriver(InternalModel):
    id: str
    version_range: str
    #: May only narrow the registry's declared capabilities.
    capabilities: dict[str, Any] = Field(default_factory=dict)


class Residency(InternalModel):
    jurisdictions: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


class Location(_Item):
    """``PK = LOCATION#<locationId>, SK = LOCATION``."""

    location_id: str = Field(min_length=1)
    kind: LocationKind
    satellite_ref: SatelliteRef | None = None
    partition: str = "aws"
    account_id: str | None = Field(default=None, pattern=r"^\d{12}$")
    region: str | None = None
    status: LocationStatus = LocationStatus.REGISTERING
    satellite_attachment: SatelliteAttachment | None = None
    #: Sparse ``satellite-attachment-index`` key; present only while attached.
    attached_satellite_ref: str | None = None
    drivers: list[LocationDriver] = Field(default_factory=list)
    residency: Residency = Field(default_factory=Residency)
    cost_tier: str = "standard"
    network_profile: str | None = None
    artifact_stores: dict[str, str] = Field(default_factory=dict)
    health: dict[str, Any] | None = None
    record_version: int = Field(default=1, ge=1)
    foundation_version: str | None = None
    #: Where the location worker is in provisioning or decommission:
    #: ``{phase, attempts, reason, ...}``; ``None`` before the first step.
    foundation_progress: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _check(self) -> Location:
        home = self.kind == LocationKind.HOME
        if home != (self.location_id == HOME_LOCATION_ID):
            raise ValueError('"home" is reserved for the kind home location')
        if home:
            if self.satellite_ref or self.satellite_attachment or self.attached_satellite_ref:
                raise ValueError("home has no satellite reference or attachment")
            return self
        if self.satellite_ref is None or self.satellite_attachment is None:
            raise ValueError("a satellite location references its satellite and attachment")
        if self.account_id is not None or self.region is not None:
            # One place for account and region: the satellite record.
            raise ValueError("a satellite location reads account and region from its satellite")
        attached = self.satellite_attachment == SatelliteAttachment.ATTACHED
        if attached != (self.attached_satellite_ref is not None):
            raise ValueError("attached_satellite_ref is present exactly while attached")
        if attached and self.attached_satellite_ref != self.satellite_ref.ref:
            raise ValueError("attached_satellite_ref must name the referenced satellite")
        if self.status == LocationStatus.DECOMMISSIONED and attached:
            raise ValueError("a decommissioned location has released its satellite")
        return self

    def enabled_driver_ids(self) -> list[str]:
        return [d.id for d in self.drivers]


class StreamSequence(InternalModel):
    """``PK = LOCATION#<locationId>, SK = STREAM#<entityKind>#<entityId>``. Schema only."""

    location_id: str
    entity_kind: ItemKind
    entity_id: str
    seq: int = Field(ge=0)
    snapshot_digest: str
    signing_key_fingerprint: str
    observed_at: UtcDateTime


class IdempotencyRecord(InternalModel):
    """``PK = REQUEST#<idempotencyKey>, SK = <operation>``."""

    idempotency_key: str = Field(min_length=1, max_length=255)
    operation: str
    payload_digest: str
    result: dict[str, Any]
    created_at: UtcDateTime
    #: DynamoDB TTL: after the client retry window.
    ttl: int


class ModelLock(InternalModel):
    """``PK = MODEL#<installationId>, SK = LOCK``: one writer per Model at a time."""

    installation_id: str
    owner: str = Field(min_length=1)
    acquired_at: UtcDateTime
    expires_at: UtcDateTime
