"""Closed status sets and kinds for every runtime-table item.

Values are stored in DynamoDB and returned by the API, so they are a persisted contract:
never rename one. Several are kebab-case (``add-deployment``, ``active-passive``,
``keep-successful``) because the design and the public API spell them that way.
"""

from __future__ import annotations

from enum import StrEnum

__all__ = [
    "HubTokenStatus",
    "PreflightStatus",
    "ArtifactReplicaStatus",
    "ArtifactSetStatus",
    "DeploymentRole",
    "DeploymentStatus",
    "FailoverMode",
    "ImageBuildStatus",
    "ItemKind",
    "LocationKind",
    "LocationStatus",
    "ModelStatus",
    "OnPartialFailure",
    "PlacementStrategy",
    "PlanStatus",
    "PreviewOperation",
    "PreviewStatus",
    "RolloutOperation",
    "RolloutStatus",
    "SatelliteAttachment",
    "SourceKind",
    "VersionStatus",
]


class ItemKind(StrEnum):
    """The ``item_kind`` attribute every item carries; first half of the status-index key."""

    MODEL = "model"
    VERSION = "version"
    ARTIFACT_SET = "artifact_set"
    ARTIFACT_REPLICA = "artifact_replica"
    DEPLOYMENT = "deployment"
    DEPLOYMENT_UNIQUENESS = "deployment_uniqueness"
    SOURCE_UNIQUENESS = "source_uniqueness"
    PLAN = "plan"
    PREVIEW = "preview"
    PREFLIGHT = "preflight"
    HUB_TOKEN = "hub_token"
    HUB_PACKAGE = "hub_package"
    ROLLOUT = "rollout"
    LOCATION = "location"
    STREAM = "stream"
    REQUEST = "request"


class ModelStatus(StrEnum):
    """Model ``aggregate_status``: derived, never written by a driver."""

    INSTALLING = "installing"
    READY = "ready"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"
    UPGRADING = "upgrading"
    REMOVING = "removing"
    REMOVED = "removed"


class VersionStatus(StrEnum):
    AVAILABLE = "available"
    REMOVING = "removing"
    REMOVED = "removed"


class ArtifactSetStatus(StrEnum):
    QUEUED = "queued"
    BUILDING = "building"
    STAGING = "staging"
    READY = "ready"
    FAILED = "failed"
    REMOVING = "removing"
    REMOVED = "removed"


class ImageBuildStatus(StrEnum):
    """One ``images{<imageKey>}`` build inside an ArtifactSet."""

    QUEUED = "queued"
    BUILDING = "building"
    READY = "ready"
    FAILED = "failed"
    REMOVING = "removing"
    REMOVED = "removed"


class ArtifactReplicaStatus(StrEnum):
    PENDING = "pending"
    REPLICATING = "replicating"
    VERIFYING = "verifying"
    READY = "ready"
    FAILED = "failed"
    REMOVING = "removing"
    REMOVED = "removed"
    CLEANUP_PENDING = "cleanup_pending"
    CLEANUP_ABANDONED = "cleanup_abandoned"


class DeploymentStatus(StrEnum):
    QUEUED = "queued"
    WAITING_FOR_ARTIFACTS = "waiting_for_artifacts"
    PROVISIONING = "provisioning"
    WAITING_FOR_CAPACITY = "waiting_for_capacity"
    READY = "ready"
    UPDATING = "updating"
    DRAINING = "draining"
    REMOVED = "removed"
    FAILED = "failed"
    CLEANUP_PENDING = "cleanup_pending"
    CLEANUP_ABANDONED = "cleanup_abandoned"


class DeploymentRole(StrEnum):
    ACTIVE = "active"
    PASSIVE = "passive"


class RolloutOperation(StrEnum):
    INSTALL = "install"
    UPGRADE = "upgrade"
    ADD_DEPLOYMENT = "add-deployment"
    PLACEMENT = "placement"


class RolloutStatus(StrEnum):
    RUNNING = "running"
    BAKING = "baking"
    ABORTING = "aborting"
    ROLLING_BACK = "rolling_back"
    ROLLBACK_FAILED = "rollback_failed"
    COMPLETED = "completed"
    ABORTED = "aborted"
    ROLLED_BACK = "rolled_back"

    @property
    def is_open(self) -> bool:
        return self in _OPEN_ROLLOUT


_OPEN_ROLLOUT = frozenset(
    {
        RolloutStatus.RUNNING,
        RolloutStatus.BAKING,
        RolloutStatus.ABORTING,
        RolloutStatus.ROLLING_BACK,
        RolloutStatus.ROLLBACK_FAILED,
    }
)


class PlanStatus(StrEnum):
    PENDING = "pending"
    APPLIED = "applied"
    REJECTED = "rejected"
    EXPIRED = "expired"
    SUPERSEDED = "superseded"


class PreviewStatus(StrEnum):
    APPLICABLE = "applicable"
    REFUSED = "refused"
    CONSUMED = "consumed"
    #: Derived at read time once ``expires_at`` passes; never written.
    EXPIRED = "expired"


class PreflightStatus(StrEnum):
    """A Hub preflight. ``expired`` is derived at read time, like a preview's."""

    RUNNING = "running"
    PASSED = "passed"
    #: The vetting refused the model; ``result.refusals`` say why.
    REFUSED = "refused"
    #: The build or its verification failed; nothing was vetted.
    FAILED = "failed"
    CONSUMED = "consumed"
    EXPIRED = "expired"


class HubTokenStatus(StrEnum):
    """The deployment Hub import token record. Only ``valid`` is ever used."""

    NOT_SET = "not_set"
    PENDING = "pending"
    VALID = "valid"
    INVALID = "invalid"


class PreviewOperation(StrEnum):
    INSTALL = "install"
    UPGRADE = "upgrade"
    ADD_DEPLOYMENT = "add-deployment"
    REMOVE_DEPLOYMENT = "remove-deployment"
    PLACEMENT_CHANGE = "placement-change"
    FAILOVER = "failover"


class PlacementStrategy(StrEnum):
    SINGLE = "single"
    ACTIVE_ACTIVE = "active-active"
    ACTIVE_PASSIVE = "active-passive"


class FailoverMode(StrEnum):
    NONE = "none"
    BEFORE_ACCEPTANCE = "before-acceptance"


class OnPartialFailure(StrEnum):
    KEEP_SUCCESSFUL = "keep-successful"
    ROLLBACK_ALL = "rollback-all"


class LocationKind(StrEnum):
    HOME = "home"
    SATELLITE = "satellite"


class LocationStatus(StrEnum):
    REGISTERING = "registering"
    PROBING = "probing"
    ENABLED = "enabled"
    DISABLED = "disabled"
    DEGRADED = "degraded"
    DECOMMISSIONING = "decommissioning"
    CLEANUP_PENDING = "cleanup_pending"
    CLEANUP_ABANDONED = "cleanup_abandoned"
    DECOMMISSIONED = "decommissioned"


class SatelliteAttachment(StrEnum):
    ATTACHED = "attached"
    RELEASED = "released"


class SourceKind(StrEnum):
    PACKAGE = "package"
    HF = "hf"
