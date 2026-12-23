"""Prompts service constants.

Generated from the former monolithic ``constants.py`` (see ``constants/__init__``).
Edit the class here; it is re-exported from the ``constants`` package unchanged.
"""

from __future__ import annotations

# =============================================================================
# Prompts Service Constants
# =============================================================================


class PromptsService:
    """Prompts Service constants for prompt templates, versions, and usage."""

    # DynamoDB table names
    PROMPTS_TABLE = "prompts"
    PROMPT_EXECUTIONS_TABLE = "prompt-executions"

    # EventBridge event source
    EVENT_SOURCE = "media-lake.prompts"

    # SQS usage-ingestion queue + DLQ logical names
    USAGE_QUEUE = "prompts-usage"
    USAGE_DLQ = "prompts-usage-dlq"

    # DLQ configuration
    MAX_RECEIVE_COUNT = 3

    # Compile endpoint per-tenant rate limit (execution-path traffic)
    COMPILE_RATE_LIMIT_PER_HOUR = 5000

    # Pass ceiling: the most definitions a segmentation prompt may hold.
    # Each definition is a full independent pass over the media, so a 10-definition
    # prompt over a 90-minute video costs ten of them; Pegasus accepts 10 per
    # request. Must match ``DEFAULT_MAX_PASS_COUNT`` in the prompts domain, which
    # is the fallback when the API Lambda has no override in its environment.
    MAX_PASS_COUNT = 10

    # Transactional outbox for prompt events and its sweep worker's metrics
    # dimension (``backend/src/prompts/workers/outbox_sweep``).
    OUTBOX_TABLE = "prompt-outbox"
    OUTBOX_SWEEP_SERVICE = "prompt-outbox-sweep"

    # Execution payloads above the DynamoDB item budget live in the runtime-data
    # bucket under ``prompts/{tenant}/{prompt}/{execution}.json``; the prefix's
    # lifecycle rule follows ``cost_retention.invocations_warm_total_days``.
    PAYLOAD_PREFIX = "prompts/"

    # SQS queue fed by ``PipelinePromptBindingsChanged``.
    BINDINGS_QUEUE = "prompts-bindings"

    # The Templates destination's service principal: the only caller whose publish
    # may carry an explicit ``version``.
    TEMPLATES_SERVICE_PRINCIPAL = "templates-service"

    # Event types (PascalCase detail-types)
    class EventTypes:
        """Prompts Service event types."""

        PROMPT_CREATED = "PromptCreated"
        PROMPT_UPDATED = "PromptUpdated"
        PROMPT_ARCHIVED = "PromptArchived"
        PROMPT_RESTORED = "PromptRestored"
        PROMPT_VERSION_PUBLISHED = "PromptVersionPublished"
        PROMPT_LABEL_MOVED = "PromptLabelMoved"

    # Inbound usage events consumed via EventBridge rules → SQS
    class ConsumedEvents:
        """Inbound events feeding usage ingestion."""

        MODEL_INVOKED = "ModelInvoked"  # source media-lake.models (with prompt_id)
        MODELS_SOURCE = "media-lake.models"
        # Pipeline save and delete announce the pipeline's prompt bindings.
        PIPELINE_PROMPT_BINDINGS_CHANGED = "PipelinePromptBindingsChanged"
        PIPELINES_SOURCE = "media-lake.pipelines"

    # Error codes (registered in error-code-catalog.md)
    class ErrorCodes:
        """Prompts Service domain error codes.

        One entry per exception class in ``backend/src/prompts/domain/errors.py``;
        the names match those classes so a code can be traced to the raise site.
        Codes are permanent once shipped — a renamed concept keeps its number.
        """

        PROMPT_NOT_FOUND = "PROMPTS-001"
        VERSION_NOT_FOUND = "PROMPTS-002"
        ALIAS_NOT_FOUND = "PROMPTS-003"
        PROMPT_REFERENCED = "PROMPTS-004"
        PROMPT_NAME_EXISTS = "PROMPTS-005"
        TEMPLATE_SYNTAX_ERROR = "PROMPTS-006"
        SLOT_VALIDATION = "PROMPTS-007"
        VERSION_IMMUTABLE = "PROMPTS-008"
        PROMPT_ARCHIVED = "PROMPTS-009"
        CANNOT_DELETE_LATEST_ALIAS = "PROMPTS-010"
        DEPRECATED_VERSION_ALIAS = "PROMPTS-011"
        RESTORE_WINDOW_EXPIRED = "PROMPTS-012"
        SYSTEM_PROMPT_READ_ONLY = "PROMPTS-013"
        # The four destination gates, in evaluation order:
        # capability (014) → integration (020) → binding (021) → cost (022).
        CAPABILITY_GATE = "PROMPTS-014"
        LIMIT_EXCEEDED = "PROMPTS-015"
        RENDERED_OUTPUT_TOO_LARGE = "PROMPTS-016"
        CONDITIONAL_RESOLUTION = "PROMPTS-017"
        OUTPUT_CONTRACT = "PROMPTS-018"
        VARIABLE_SYSTEM_OVERLAP = "PROMPTS-019"
        INTEGRATION_GATE = "PROMPTS-020"
        BINDING_GATE = "PROMPTS-021"
        COST_GATE = "PROMPTS-022"
        ENTITY_REF = "PROMPTS-023"
        SEGMENT_DEFINITION = "PROMPTS-024"
        UNSUBSTITUTED_REF = "PROMPTS-025"
        PROMPT_SLUG_EXISTS = "PROMPTS-026"
        INVALID_SLUG = "PROMPTS-027"
        AMBIGUOUS_PROMPT_REFERENCE = "PROMPTS-028"
        EXECUTION_NOT_FOUND = "PROMPTS-029"
        # prompts v3
        PARTIAL_NOT_AVAILABLE = "PROMPTS-030"
        VARIANTS_NOT_AVAILABLE = "PROMPTS-031"
        CONTENT_VALIDATION = "PROMPTS-032"
        LABEL_NOT_FOUND = "PROMPTS-033"
        LABEL_READ_ONLY = "PROMPTS-034"
        INSUFFICIENT_BUMP = "PROMPTS-035"
        LABEL_IN_USE = "PROMPTS-036"
        LABEL_MOVE_NEEDS_CONFIRMATION = "PROMPTS-037"
        NO_MATCHING_VERSION = "PROMPTS-038"
        IMPORT_ONLY_FIELD = "PROMPTS-039"
        MAJOR_PUBLISH_NEEDS_PERSON = "PROMPTS-040"

    class SSMPaths:
        """SSM parameter paths for Prompts Service resources."""

        @staticmethod
        def prompts_table_name(resource_prefix: str, environment: str) -> str:
            """Get SSM path for prompts table name."""
            return f"/{resource_prefix}/{environment}/prompts/table-name"

        @staticmethod
        def prompts_table_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for prompts table ARN."""
            return f"/{resource_prefix}/{environment}/prompts/table-arn"

        @staticmethod
        def executions_table_name(resource_prefix: str, environment: str) -> str:
            """Get SSM path for prompt-executions table name."""
            return f"/{resource_prefix}/{environment}/prompts/executions-table-name"

        @staticmethod
        def executions_table_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for prompt-executions table ARN."""
            return f"/{resource_prefix}/{environment}/prompts/executions-table-arn"

        @staticmethod
        def api_lambda_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for prompts API Lambda ARN."""
            return f"/{resource_prefix}/{environment}/prompts/api-lambda-arn"
