"""Reviews service constants.

Follows the ``constants`` package convention (see ``constants/__init__``): the
class is defined here and re-exported unchanged from the package root.

Infrastructure substrate — the reviews table lives in
DataPlaneStack (architecture spine §Structural Seed) and every other resource in
``ReviewServiceStack``, which consumes cross-tier references from SSM.
"""

from __future__ import annotations


class ReviewService:
    """Review Service constants — human-in-the-loop review lifecycle."""

    # DynamoDB single table (owned by DataPlaneStack). Physical name resolves to
    # ``{prefix}-{env}-reviews`` via ``ResourceNames.table_name``.
    REVIEWS_TABLE = "reviews"

    # TTL attribute — reaps 24h idempotency records.
    TTL_ATTRIBUTE = "ttl"

    # The two GSIs (no others without a design change).
    GSI_ASSIGNEE = "GSI2"  # My Reviews / Next Review authoritative queue reads
    GSI_ASSET = "GSI4"  # duplicate detection + asset-deletion

    # EventBridge event source.
    EVENT_SOURCE = "media-lake.reviews"

    # FGAC category + OpenSearch projection index (SUP-1 Streams-fed).
    FGAC_CATEGORY = "reviews"
    OPENSEARCH_INDEX = "reviews-0001"

    # Per-domain Lambda layer name.
    DOMAIN_LAYER = "domain-reviews"

    # ── Scheduler quota guardrail ────────────────────────────────
    # Each review holds up to two per-review EventBridge Scheduler entries
    # (timeout + SLA breach), auto-deleted after fire (``ActionAfterCompletion:
    # DELETE``). Worst case (1M reviews/tenant × 2) clears the 10M-default-schedule
    # quota ~5×; this alarm is the operational tripwire (the sweep-worker fallback
    # stays documented-only per the resolved ruling). Threshold ≈ 80% of the 10M
    # default quota so on-call is paged with ample headroom to react before
    # CreateSchedule starts throttling.
    SCHEDULE_COUNT_ALARM_THRESHOLD = 8_000_000

    # Prefix for per-review EventBridge Scheduler schedule names (timeout + SLA).
    # Used to scope the reviews-api scheduler control-plane IAM grant by ARN.
    #
    # The FULL name is ``{resource_prefix}-{environment}-{SCHEDULE_NAME_PREFIX}{kind}-{id}``
    # — see :meth:`schedule_name_prefix`. The deployment namespace is NOT optional:
    # an unprefixed schedule escapes every prefix-scoped teardown sweep (the
    # cleanup pipeline matches ``name.startswith(prefix)``) and collides across
    # environments that share an account. Same convention as
    # ``schema``'s ARCHIVE_SCHEDULE_NAME_PREFIX.
    SCHEDULE_NAME_PREFIX = "reviews-"

    @staticmethod
    def schedule_name_prefix(resource_prefix: str, environment: str) -> str:
        """Deployment-namespaced schedule-name stem, e.g. ``<prefix>-dev-reviews-``.

        The single source for both the IAM grant's ARN pattern and the runtime
        adapter's name construction. Computed here so the grant cannot be scoped
        to a shape the adapter no longer produces — a drift that presents as
        AccessDenied on CreateSchedule at review-creation time.
        """
        return f"{resource_prefix}-{environment}-{ReviewService.SCHEDULE_NAME_PREFIX}"

    class EventTypes:
        """Review Service event detail-types (PascalCase).

        Mirrors ``shared_utilities.EventTypes.REVIEW_*``; kept here so infra code
        (EventBridge rule ``detail_type`` lists) does not import the runtime
        shared-utilities layer.
        """

        REVIEW_CREATED = "ReviewCreated"
        REVIEW_UPDATED = "ReviewUpdated"
        REVIEW_CANCELLED = "ReviewCancelled"
        REVIEW_ASSIGNED = "ReviewAssigned"
        REVIEW_REASSIGNED = "ReviewReassigned"
        REVIEW_DECISION_SUBMITTED = "ReviewDecisionSubmitted"
        REVIEW_CHANGES_REQUESTED = "ReviewChangesRequested"
        REVIEW_RESUBMITTED = "ReviewResubmitted"
        ANNOTATION_CREATED = "AnnotationCreated"
        COMMENT_CREATED = "CommentCreated"
        REVIEW_SLA_BREACHED = "ReviewSlaBreached"
        REVIEW_ASSET_DELETED = "ReviewAssetDeleted"
        REVIEW_TYPE_UPDATED = "ReviewTypeUpdated"
        REVIEW_QUEUE_UPDATED = "ReviewQueueUpdated"
        REVIEW_QUEUED = "ReviewQueued"
        REVIEW_CLAIMED = "ReviewClaimed"
        REVIEW_RELEASED = "ReviewReleased"
        REVIEW_MOVED = "ReviewMoved"
        REVIEW_FILTER_UPDATED = "ReviewFilterUpdated"

    class ConsumedEvents:
        """Cross-domain detail-types the ``reviews-events`` worker consumes.

        Asset-deletion detail-types are published by the assets domain
        (source ``media-lake.assets``); ``AgentHumanReviewNeeded`` by the agents
        domain (source ``media-lake.agents``).
        """

        ASSET_MOVED_TO_TRASH = "AssetMovedToTrash"
        ASSET_PERMANENTLY_DELETED = "AssetPermanentlyDeleted"
        AGENT_HUMAN_REVIEW_NEEDED = "AgentHumanReviewNeeded"
        #: person-faces, published by the entities proposal outbox.
        IDENTITY_PROPOSAL_OPENED = "IdentityProposalOpened"
        IDENTITY_PROPOSAL_CLOSED = "IdentityProposalClosed"
        IDENTITY_PROPOSAL_APPLY_FAILED = "IdentityProposalApplyFailed"

        ASSET_SOURCE = "media-lake.assets"
        AGENT_SOURCE = "media-lake.agents"
        ENTITIES_SOURCE = "media-lake.entities"

    class SSMPaths:
        """SSM parameter paths for Review Service cross-tier references.

        The reviews table lives in DataPlaneStack; ``ReviewServiceStack`` resolves
        it (name, ARN, stream ARN) from these paths — no direct cross-stack
        reference (AGENTS.md CDK rule 5: SSM only across the core/data/service
        tiers).
        """

        @staticmethod
        def table_name(resource_prefix: str, environment: str) -> str:
            """Get SSM path for the reviews table name."""
            return f"/{resource_prefix}/{environment}/reviews/table-name"

        @staticmethod
        def table_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for the reviews table ARN."""
            return f"/{resource_prefix}/{environment}/reviews/table-arn"

        @staticmethod
        def table_stream_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for the reviews table DynamoDB Streams ARN."""
            return f"/{resource_prefix}/{environment}/reviews/table-stream-arn"

        @staticmethod
        def scheduler_role_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for the EventBridge Scheduler target role ARN."""
            return f"/{resource_prefix}/{environment}/reviews/scheduler-role-arn"
