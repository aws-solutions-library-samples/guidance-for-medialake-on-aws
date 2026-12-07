"""Agents service constants.

Generated from the former monolithic ``constants.py`` (see ``constants/__init__``).
Edit the class here; it is re-exported from the ``constants`` package unchanged.
"""

from __future__ import annotations

from constants._bedrock import BedrockModels
from hydration import latest_agent_version

# =============================================================================
# Agents Service Constants
# =============================================================================


class AgentsServiceConstants:
    """Constants for the Agents Service."""

    # Default foundation model for the interface agent when no configuration
    # chooses one: the bare ID of the default ``default_claude_model``
    # (Claude Sonnet 5.5). AgentsService resolves a bare ID to the in-Region ID or
    # the geographic profile that serves the deployment Region
    # (BedrockModels.inference_id); a prefixed ID in config is a pin.
    DEFAULT_INTERFACE_AGENT_MODEL_ID = BedrockModels.claude_model_id(
        BedrockModels.DEFAULT_CLAUDE_MODEL
    )

    # Interface agent container image tag — the shipped version, derived from the
    # highest version directory under extensions/agents/interface-agent.
    INTERFACE_AGENT_IMAGE_TAG = latest_agent_version("interface-agent")

    #: Days an invocation record is retained before DynamoDB TTL removes it.
    #:
    #: Longer than the cost-fact hot window (7 days) because a cost fact that
    #: expires has already been archived to the cold tier, while an invocation
    #: record has no cold tier — this number IS its full retention. A month is
    #: enough operational history to debug against and still bounds a table that
    #: previously grew without limit.
    INVOCATION_TTL_DAYS = 30

    # Interface Agent system agent identifier (platform-scoped).
    INTERFACE_AGENT_ID = "agent_interface"

    # ID prefixes for generated identifiers.
    ID_PREFIX_AGENT = "agent_"
    ID_PREFIX_SKILL = "skill_"
    ID_PREFIX_REVISION = "rev_"
    ID_PREFIX_SESSION = "sess_"
    ID_PREFIX_INVOCATION = "inv_"
    ID_PREFIX_REGISTRATION = "reg_"

    # Limits
    MAX_AGENTS_PER_TENANT = 100
    MAX_INSTRUCTIONS_LENGTH = 10_000
    MAX_TAGS = 20
    MAX_TAG_LENGTH = 50
    MAX_SKILLS_PER_AGENT = 50
    MAX_TOOLS_PER_AGENT = 50
    MAX_SESSIONS_PER_USER = 100
    MAX_MESSAGES_PER_SESSION = 1000
    MAX_CONTEXT_PAYLOAD_BYTES = 256 * 1024  # 256 KB

    # Registration TTL (seconds) — must exceed max turn duration.
    REGISTRATION_TTL_SECONDS = 900  # 15 min

    # Deploy-to-invocable budget.
    DEPLOY_TO_INVOCABLE_MINUTES = 5

    # Disable-to-refusal budget.
    DISABLE_TO_REFUSAL_SECONDS = 10

    # Memory defaults
    MEMORY_RETRIEVAL_TOP_K = 3
    MEMORY_RETRIEVAL_THRESHOLD = 0.5

    # Runtime classes
    RUNTIME_INTERFACE = "interface"
    RUNTIME_WORKFLOW = "workflow"
    RUNTIME_GENERIC = "generic"

    # Event source (EventBridge)
    EVENT_SOURCE = "media-lake.agents"

    # ------------------------------------------------------------------
    # Agent Fabric. These are
    # constants, not deploy-config keys.
    # ------------------------------------------------------------------
    #: The one runtime endpoint every run uses.
    RUNTIME_ENDPOINT_NAME = "live"

    #: GSI3's INCLUDE projection: the run-lookup fields a run lookup returns, plus
    #: trace_id. Must equal the backend's ``_RUN_PROJECTION_FIELDS``.
    RUN_INDEX_PROJECTION: tuple[str, ...] = (
        "tenant_id",
        "actor",
        "run_kind",
        "status",
        "cap",
        "teams",
        "expires_at",
        "trace_id",
    )

    #: The internal gateway's MCP versions (``protocol_versions``).
    GATEWAY_MCP_VERSIONS: tuple[str, ...] = ("2025-03-26", "2025-06-18", "2025-11-25", "2026-07-28")

    #: The external public client's callbacks. claude.ai's remote
    #: MCP callback and the loopback callbacks of the documented local clients:
    #: Claude Code's default listener, and mcp-remote (Kiro) on the port AWS's
    #: AgentCore Gateway post uses. [assumption: the loopback ports]
    EXTERNAL_CLIENT_CALLBACK_URLS: tuple[str, ...] = (
        "https://claude.ai/api/mcp/auth_callback",
        "http://localhost:3118/callback",
        "http://localhost:3334/oauth/callback",
        "http://localhost:8080/callback",
    )
    #: Longest a delegation may wait for its child.
    DELEGATION_DEADLINE_CAP_SECONDS = 840
    #: Lifetime of a run-store presigned GET.
    RUN_STORE_PRESIGN_SECONDS = 300
    #: Run tombstone and tenant-erased marker TTLs.
    RUN_TOMBSTONE_TTL_DAYS = 365
    TENANT_ERASED_MARKER_TTL_DAYS = 7
    #: An OAuth attempt row lives 24 hours.
    OAUTH_ATTEMPT_TTL_SECONDS = 24 * 60 * 60
    #: The timings: built to, not interim values.
    RUNTIME_START_TIMEOUT_SECONDS = 2 * 60
    ACTION_OUTCOME_GRACE_SECONDS = 15 * 60
    RECONCILIATION_GRACE_SECONDS = 24 * 60 * 60
    SERVER_VALIDATION_TIMEOUT_SECONDS = 10 * 60
    #: CloudWatch metrics namespace; POWERTOOLS_METRICS_NAMESPACE.
    METRIC_NAMESPACE = "MediaLake/Agents"
    #: Reserved concurrency of each dev-only live-check fixture function.
    LIVE_CHECK_FIXTURE_RESERVED_CONCURRENCY = 2
    #: Daily run-archive purge, 03:17 UTC [assumption: time].
    RUN_ARCHIVE_PURGE_SCHEDULE = "cron(17 3 * * ? *)"
    #: The sparse run lookup index on the agents table.
    RUN_INDEX_NAME = "GSI3"
    #: Consumer queues behind the stream dispatcher, suffixes of
    #: ``{prefix}-{env}-agents-``.
    QUEUE_OUTBOX_RELAY = "outbox-relay"
    QUEUE_COST_FACT_ARCHIVER_IN = "cost-fact-archiver-in"
    QUEUE_RUN_ARCHIVER = "run-archiver"
    QUEUE_DEPROVISION_FINAL_PASS = "deprovision-final-pass"
    #: Run archive cold-tier purpose (a second ColdTierTable beside cost facts).
    RUN_ARCHIVE_PURPOSE = "runs"

    class TransactionSearch:
        """CloudWatch Transaction Search, ensured by the deploy when runtime tracing is on."""

        RESOURCE_TYPE = "Custom::AgentsTransactionSearch"
        #: The agentcore CLI's name too, so both tools converge on one policy.
        POLICY_NAME = "TransactionSearchXRayAccess"
        SPANS_LOG_GROUP = "aws/spans"
        APPLICATION_SIGNALS_LOG_GROUP = "/aws/application-signals/data"
        #: Switching the destination calls application-signals:StartDiscovery as the
        #: caller, which creates this service-linked role and a CloudTrail
        #: service-linked channel when the account has neither.
        APPLICATION_SIGNALS_SERVICE = "application-signals.cloudwatch.amazonaws.com"
        APPLICATION_SIGNALS_SLR_NAME = "AWSServiceRoleForCloudWatchApplicationSignals"
        APPLICATION_SIGNALS_CHANNEL_PREFIX = "aws-service-channel/application-signals/"
        #: Bump to re-run the handler on every environment.
        REVISION = "1"
        #: The factory prefixes ``{prefix}-{env}-``.
        HANDLER_FUNCTION_NAME = "agents-transaction-search"
        HANDLER_TIMEOUT_MINUTES = 10
        HANDLER_MEMORY_MB = 256
        #: The isComplete poller: one GetTraceSegmentDestination per invocation.
        WAIT_FUNCTION_NAME = "agents-transaction-search-wait"
        WAIT_FUNCTION_TIMEOUT_SECONDS = 60
        #: The switch to CloudWatchLogs takes about 10 minutes to become active
        #: (AgentCore Observability get-started guide). The Provider polls every
        #: QUERY_INTERVAL_SECONDS; is_complete fails with a clear "still PENDING"
        #: message after ACTIVE_WAIT_MINUTES, inside the framework's own
        #: TOTAL_TIMEOUT_MINUTES backstop.
        QUERY_INTERVAL_SECONDS = 30
        ACTIVE_WAIT_MINUTES = 25
        TOTAL_TIMEOUT_MINUTES = 30

    class EventTypes:
        """Agents Service event detail-types (PascalCase)."""

        AGENT_CREATED = "AgentCreated"
        AGENT_UPDATED = "AgentUpdated"
        AGENT_DELETED = "AgentDeleted"
        AGENT_STATUS_CHANGED = "AgentStatusChanged"
        AGENT_HUMAN_REVIEW_NEEDED = "AgentHumanReviewNeeded"
        SKILL_CREATED = "SkillCreated"
        SKILL_PUBLISHED = "SkillPublished"
        SESSION_CREATED = "SessionCreated"

    class ErrorCodes:
        """Machine-readable error codes for the Agents Service (AGENTS-0xx)."""

        AGENT_NOT_FOUND = "AGENTS-001"
        AGENT_NAME_CONFLICT = "AGENTS-002"
        AGENT_INVALID_TRANSITION = "AGENTS-003"
        AGENT_NOT_DEPLOYED = "AGENTS-004"
        AGENT_DISABLED = "AGENTS-005"
        AGENT_QUOTA_EXCEEDED = "AGENTS-006"
        AGENT_RATE_LIMITED = "AGENTS-007"
        AGENT_MODEL_NOT_ALLOWED = "AGENTS-008"
        SKILL_NOT_FOUND = "AGENTS-010"
        SKILL_VERSION_NOT_FOUND = "AGENTS-011"
        SKILL_NAME_CONFLICT = "AGENTS-012"
        SESSION_NOT_FOUND = "AGENTS-020"
        SESSION_EXPIRED = "AGENTS-021"
        REGISTRATION_NOT_FOUND = "AGENTS-030"
        REGISTRATION_MISMATCH = "AGENTS-031"
        REGISTRATION_EXPIRED = "AGENTS-032"
        INVOCATION_NOT_FOUND = "AGENTS-040"
        INVOCATION_TIMEOUT = "AGENTS-041"
        TOOL_POLICY_VIOLATION = "AGENTS-050"
        TOOL_NOT_FOUND = "AGENTS-051"
        SYSTEM_AGENT_PROTECTED = "AGENTS-060"
        CONTEXT_PAYLOAD_INVALID = "AGENTS-070"
        CONTEXT_PAYLOAD_TOO_LARGE = "AGENTS-071"
