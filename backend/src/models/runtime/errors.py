"""Typed errors for runtime model packages, the driver registry and the capability policy.

Every refusal carries a stable ``code`` so a caller — CI, the import
path, the deploy worker or the API — can branch on it without parsing a message. A
manifest can fail several checks at once; :class:`ManifestError` keeps every
:class:`Issue` so CI reports all of them in one run, and its ``code`` is the first.

Pure Python: no AWS, no I/O.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

__all__ = [
    "CapabilityRefusedError",
    "DriverError",
    "ErrorCode",
    "Issue",
    "ManifestError",
    "NamingError",
    "PlacementError",
    "PreviewError",
    "RegistryError",
    "RuntimeModelError",
    "SourceConflictError",
    "StateError",
]


class ErrorCode(StrEnum):
    """Stable refusal codes. Values are part of the API and CI contract: never rename."""

    # Manifest shape and pins
    MANIFEST_INVALID = "MANIFEST_INVALID"
    MANIFEST_FORBIDDEN_KEY = "MANIFEST_FORBIDDEN_KEY"
    IMAGE_UNPINNED = "IMAGE_UNPINNED"
    REVISION_UNPINNED = "REVISION_UNPINNED"
    SHA256_MISSING = "SHA256_MISSING"
    LICENSE_DISALLOWED = "LICENSE_DISALLOWED"
    PLATFORM_BINDING_REFUSED = "PLATFORM_BINDING_REFUSED"
    # Driver references
    DRIVER_UNKNOWN = "DRIVER_UNKNOWN"
    DRIVER_NOT_ACCEPTED = "DRIVER_NOT_ACCEPTED"
    DRIVER_VERSION_UNSATISFIED = "DRIVER_VERSION_UNSATISFIED"
    DRIVER_CONFIG_INVALID = "DRIVER_CONFIG_INVALID"
    IMAGE_CONTRACT_MISMATCH = "IMAGE_CONTRACT_MISMATCH"
    # Capability policy
    DRIVER_CAPABILITY_REFUSED = "DRIVER_CAPABILITY_REFUSED"
    # The registry file itself
    REGISTRY_INVALID = "REGISTRY_INVALID"
    # Physical names
    NAME_TOO_LONG = "NAME_TOO_LONG"
    NAME_INVALID = "NAME_INVALID"
    #: A physical name is held by a resource this Deployment does not own (never renamed).
    NAME_CONFLICT = "NAME_CONFLICT"
    # Placement policy and previews
    PLACEMENT_UNSUPPORTED = "PLACEMENT_UNSUPPORTED"
    PLACEMENT_INVALID = "PLACEMENT_INVALID"
    DATA_RESIDENCY_REFUSED = "DATA_RESIDENCY_REFUSED"
    ROLLOUT_DEADLINE_INVALID = "ROLLOUT_DEADLINE_INVALID"
    MIN_READY_VIOLATION = "MIN_READY_VIOLATION"
    FAILOVER_UNSUPPORTED = "FAILOVER_UNSUPPORTED"
    ROLLOUT_IN_PROGRESS = "ROLLOUT_IN_PROGRESS"
    PREVIEW_EXPIRED = "PREVIEW_EXPIRED"
    PREVIEW_NOT_FOUND = "PREVIEW_NOT_FOUND"
    PREVIEW_STALE = "PREVIEW_STALE"
    PLAN_STALE = "PLAN_STALE"
    DLC_DIGEST_UNRESOLVED = "DLC_DIGEST_UNRESOLVED"
    LATENCY_CONSTRAINT_VIOLATED = "LATENCY_CONSTRAINT_VIOLATED"
    COST_CONSTRAINT_VIOLATED = "COST_CONSTRAINT_VIOLATED"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    BUDGET_ACK_REQUIRED = "BUDGET_ACK_REQUIRED"
    PLAN_EXPIRED = "PLAN_EXPIRED"
    PREVIEW_MISMATCH = "PREVIEW_MISMATCH"
    PREVIEW_CONSUMED = "PREVIEW_CONSUMED"
    # Hub preflight and the Hub import token
    PREFLIGHT_NOT_FOUND = "PREFLIGHT_NOT_FOUND"
    PREFLIGHT_EXPIRED = "PREFLIGHT_EXPIRED"
    #: Still running, or the vetting refused the model (the result names the rules).
    PREFLIGHT_NOT_PASSED = "PREFLIGHT_NOT_PASSED"
    #: Bound to another operation, installation, source, commit, profile, catalog or rules.
    PREFLIGHT_MISMATCH = "PREFLIGHT_MISMATCH"
    PREFLIGHT_CONSUMED = "PREFLIGHT_CONSUMED"
    #: A Hub install or upgrade sent no preflight ID.
    PREFLIGHT_REQUIRED = "PREFLIGHT_REQUIRED"
    #: Not in the reviewed catalog, and ``models.huggingface.admin_import`` is off.
    HUB_IMPORT_NOT_ALLOWED = "HUB_IMPORT_NOT_ALLOWED"
    #: The token value is not a Hugging Face token (shape only; validity is TOKEN_CHECK's).
    HUB_TOKEN_INVALID = "HUB_TOKEN_INVALID"
    #: This deployment has no Hub import secret configured.
    HUB_TOKEN_UNAVAILABLE = "HUB_TOKEN_UNAVAILABLE"
    #: The location's region does not offer the instance type for SageMaker endpoints.
    INSTANCE_TYPE_UNAVAILABLE = "INSTANCE_TYPE_UNAVAILABLE"
    #: The location's endpoint quota for the instance type has no room left.
    QUOTA_EXCEEDED = "QUOTA_EXCEEDED"
    # Runtime table transitions
    SOURCE_CONFLICT = "SOURCE_CONFLICT"
    SOURCE_KEY_INVALID = "SOURCE_KEY_INVALID"
    IDEMPOTENCY_KEY_REUSED = "IDEMPOTENCY_KEY_REUSED"
    VERSION_IN_USE = "VERSION_IN_USE"
    VERSION_TOKEN_STALE = "VERSION_TOKEN_STALE"
    STATE_CONFLICT = "STATE_CONFLICT"
    MODEL_LOCKED = "MODEL_LOCKED"
    RECORD_VERSION_CONFLICT = "RECORD_VERSION_CONFLICT"
    DEPLOYMENT_EXISTS = "DEPLOYMENT_EXISTS"
    DEPLOYKEY_NOT_HELD = "DEPLOYKEY_NOT_HELD"
    UNINSTALL_BLOCKED = "UNINSTALL_BLOCKED"
    NOT_FOUND = "NOT_FOUND"
    TRANSACTION_TOO_LARGE = "TRANSACTION_TOO_LARGE"
    # Location lifecycle
    LOCATION_IN_USE = "LOCATION_IN_USE"
    #: Attach: the satellite is not ``active`` (pending, decommissioning…).
    SATELLITE_NOT_ACTIVE = "SATELLITE_NOT_ACTIVE"
    #: Only ``PLATFORM``-owned satellites host runtime models (F6 = A).
    SATELLITE_NOT_PLATFORM = "SATELLITE_NOT_PLATFORM"
    #: The satellite already carries a ``model_runtime`` extension.
    SATELLITE_ALREADY_ATTACHED = "SATELLITE_ALREADY_ATTACHED"
    #: Only the ``aws`` partition is supported.
    PARTITION_UNSUPPORTED = "PARTITION_UNSUPPORTED"
    #: The location id is taken.
    LOCATION_EXISTS = "LOCATION_EXISTS"
    #: A Hub install named an instance the weights do not fit, or one outside the profile.
    INSTANCE_NOT_ALLOWED = "INSTANCE_NOT_ALLOWED"
    #: A location session's source identity is not user.<id> or system.<component>.
    SOURCE_IDENTITY_INVALID = "SOURCE_IDENTITY_INVALID"
    #: The location manager may not request this operation (replicate-image is the replicator's).
    OPERATION_NOT_ALLOWED = "OPERATION_NOT_ALLOWED"
    #: The location's foundation has not recorded what the operation needs yet.
    LOCATION_NOT_READY = "LOCATION_NOT_READY"
    LOCATION_PROTECTED = "LOCATION_PROTECTED"
    # Status reasons recorded on items; never raised by this package
    ROLLOUT_DEADLINE_EXCEEDED = "ROLLOUT_DEADLINE_EXCEEDED"
    ROLLOUT_ABORTED = "ROLLOUT_ABORTED"
    #: A baking wave's invocation error rate passed ``abort.maxErrorRatePct``.
    ROLLOUT_ERROR_RATE_EXCEEDED = "ROLLOUT_ERROR_RATE_EXCEEDED"
    CLEANUP_UNVERIFIED = "CLEANUP_UNVERIFIED"
    CLEANUP_ABANDONED = "CLEANUP_ABANDONED"
    DEADLINE_EXCEEDED = "DEADLINE_EXCEEDED"
    #: SageMaker rolled an endpoint update back to the previous config.
    UPGRADE_ROLLED_BACK = "UPGRADE_ROLLED_BACK"
    #: A ``ready`` Deployment's resource is missing or unhealthy (probe).
    RESOURCE_MISSING = "RESOURCE_MISSING"
    #: The driver's provisioning failed for a reason waiting does not fix.
    PROVISION_FAILED = "PROVISION_FAILED"
    #: The ArtifactSet (or its image for the Deployment's ``imageKey``) failed.
    ARTIFACTS_FAILED = "ARTIFACTS_FAILED"
    # The model-build state machine; recorded on ArtifactSets
    #: A CodeBuild build did not succeed, or ran as another role or project.
    BUILD_FAILED = "BUILD_FAILED"
    #: An image receipt, tag or ECR digest disagrees with what was built.
    IMAGE_DIGEST_MISMATCH = "IMAGE_DIGEST_MISMATCH"
    #: The staged ``_bundle.json`` or an object receipt disagrees with the bundle digest.
    BUNDLE_DIGEST_MISMATCH = "BUNDLE_DIGEST_MISMATCH"
    #: A conditional write found a different object already at a content-addressed key.
    ARTIFACT_CONFLICT = "ARTIFACT_CONFLICT"
    #: A fetched file's SHA-256 or size differs from its pin.
    HASH_MISMATCH = "HASH_MISMATCH"
    #: A DLC ``uri`` image is not digest-pinned in an allowed registry.
    IMAGE_REGISTRY_REFUSED = "IMAGE_REGISTRY_REFUSED"


class RuntimeModelError(Exception):
    """Base for every typed refusal in this package."""

    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(f"{code.value}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Issue:
    """One failed check. ``loc`` is the dotted path into the manifest (``spec.images.0.ref``)."""

    code: ErrorCode
    loc: str
    message: str

    def __str__(self) -> str:
        return f"{self.code.value} at {self.loc or '<root>'}: {self.message}"


class ManifestError(RuntimeModelError):
    """A ModelPackage manifest failed shape or registry validation."""

    def __init__(self, issues: list[Issue] | tuple[Issue, ...]) -> None:
        if not issues:
            raise ValueError("ManifestError needs at least one issue")
        self.issues: tuple[Issue, ...] = tuple(issues)
        super().__init__(self.issues[0].code, "; ".join(str(i) for i in self.issues))

    @property
    def codes(self) -> frozenset[ErrorCode]:
        return frozenset(i.code for i in self.issues)


class RegistryError(RuntimeModelError):
    """The trusted driver registry (or a driver config schema) is malformed."""


class DriverError(RuntimeModelError):
    """A driver reference cannot be resolved or used in this state."""


class CapabilityRefusedError(RuntimeModelError):
    """The capability policy refuses this driver for this profile class."""

    def __init__(self, message: str, failed_requirements: tuple[str, ...]) -> None:
        super().__init__(ErrorCode.DRIVER_CAPABILITY_REFUSED, message)
        self.failed_requirements = failed_requirements


class NamingError(RuntimeModelError):
    """A deterministic physical name cannot be built within the platform limits."""


class PlacementError(RuntimeModelError):
    """A placement policy is refused: unsupported in this phase or invalid."""


class PreviewError(RuntimeModelError):
    """A mutating call names a preview it cannot use: expired, stale, consumed…"""


class PlanStaleError(RuntimeModelError):
    """A plan confirm found a record the plan evaluated changed: ``PLAN_STALE``."""


class PreflightError(RuntimeModelError):
    """A Hub install or upgrade cannot use the preflight it named."""


class StateError(RuntimeModelError):
    """A runtime-table transition is refused by its condition."""


class SourceConflictError(StateError):
    """The ``sourceKey`` already belongs to a live installation.

    The caller returns ``existing_installation_id`` to the client instead of creating a
    second Model: an administrator adds a Deployment to it rather than reinstalling.
    """

    def __init__(self, source_key: str, existing_installation_id: str) -> None:
        super().__init__(
            ErrorCode.SOURCE_CONFLICT,
            f"{source_key} is already installed as {existing_installation_id}",
        )
        self.source_key = source_key
        self.existing_installation_id = existing_installation_id
