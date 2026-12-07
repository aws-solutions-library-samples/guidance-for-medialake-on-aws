"""Canonical shared enum definitions for Media Lake.

Single source of truth for cross-domain enums. All member VALUES are
lowercase snake_case; member NAMES use UPPERCASE Python convention.

Usage:
    from shared_utilities.enums import AssetStatus, PipelineDeploymentStatus
"""

from enum import StrEnum


class AssetStatus(StrEnum):
    """Valid lifecycle statuses for an asset.

    Canonical target vocabulary is staged|in_review|active|archived|deleted;
    legacy values are retained for back-compat (reconciliation is a separate migration).
    """

    DRAFT = "draft"
    UPLOADING = "uploading"
    PROCESSING = "processing"
    # Portal-staging status: asset is queued for review before activation.
    STAGED = "staged"
    ACTIVE = "active"
    PUBLISHED = "published"
    IN_REVIEW = "in_review"
    APPROVED = "approved"
    QUARANTINED = "quarantined"
    ARCHIVED = "archived"
    DELETED = "deleted"
    ERROR = "error"


class PipelineDeploymentStatus(StrEnum):
    """Pipeline deployment lifecycle stages."""

    DRAFT = "draft"
    INITIALIZING = "initializing"
    VALIDATING = "validating"
    CREATING_RESOURCES = "creating_resources"
    PROCESSING_NODES = "processing_nodes"
    BUILDING_ASL = "building_asl"
    CREATING_STATE_MACHINE = "creating_state_machine"
    CREATING_EVENT_RULES = "creating_event_rules"
    FINALIZING = "finalizing"
    DEPLOYED = "deployed"
    FAILED = "failed"
    DELETING = "deleting"
    PAUSED = "paused"


class PipelineExecutionStatus(StrEnum):
    """Pipeline execution statuses."""

    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    ABORTED = "aborted"
    CACHED = "cached"
