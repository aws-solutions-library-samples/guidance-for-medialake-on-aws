"""Shared utilities layer for all Media Lake Lambda functions.

This layer provides common middleware, helpers, and utilities that eliminate
code duplication across API and background Lambda handlers.

Modules:
    time_utils: Timestamp formatting, TTL calculation, durations
    id_utils: ID generation, UUID validation, sortable IDs
    pagination: Cursor encoding/decoding, paginated responses
    api_helpers: Request parsing, response formatting, JWT extraction
    request_context: Request-scoped context via contextvars
    exception_handlers: Centralized exception → HTTP mapping
    middleware: Single lambda_handler decorator
    dynamo_utils: Update expressions, batch ops, lazy tables
    string_utils: Sanitization, serialization, formatting
    s3_utils: S3 key generation, presigned URLs, batch ops
    auth_utils: Tenant isolation, RBAC, self-access checks
    service_urls: The ONE resolver for internal service URLs (PLATFORM_API_BASE_URL
        + ServicePaths). Never read a per-service URL env var directly.
    observability: Business metrics, timed operations
    config_utils: Secrets, SSM, env vars with caching
    custom_tags: User-configured resource tags for runtime provisioners
    health: Canonical health bands + lifecycle vocabulary and scoring
    error_taxonomy: Retryable/terminal error classification
    dlq_events: Failed-message store keys and state machine
    queue_tags: Managed-queue discovery tags for runtime-created queues
    cost: The CostFact contract and the only money arithmetic in the platform
    archival: The hot->cold tier transition, in the one order that cannot lose data
    budget_guard: Pre-flight spend check for callers that price their own facts
    display_art: Curated presentation art (entity key art, collection covers) —
        validation, content-addressed keys, storage and supersede. NOT the asset
        catalog: a display object is never a Representation, so it can never
        appear in asset search.

Usage:
    from shared_utilities import utc_iso, new_id, parse_request_body
    from shared_utilities.middleware import api_middleware
    from shared_utilities.request_context import get_request_context

Submodule-only imports (they construct AWS clients or register routes, so they are
deliberately not re-exported at package level):
    from shared_utilities.metrics_gateway import CloudWatchMetricsGateway
    from shared_utilities.health_route import register_health_route
    from shared_utilities.sqs_send import send_message
    from shared_utilities.display_art import store_art, mark_superseded
    from shared_utilities.replay_override import OverrideSpec
    from shared_utilities.cold_store import AthenaIcebergColdStore
    from shared_utilities.rates import get_rates_client
"""

__version__ = "2.0.0"

# Re-export the most commonly used functions at package level
from shared_utilities.api_helpers import (
    error_response,
    get_client_ip,
    get_header,
    get_jwt_claims,
    get_tenant_id,
    get_tenant_id_from_context,
    get_user_id,
    get_user_id_from_context,
    json_response,
    no_content_response,
    paginated_response,
    parse_request_body,
    to_camel_case_dict,
)

# Hot->cold tier transition (pure; the cold-store adapter itself is submodule-only)
from shared_utilities.archival import (
    ArchivalError,
    ArchiveOutcome,
    archive_expired_record,
    process_expiry_batch,
)

# Batch operation models
from shared_utilities.batch_models import (
    BatchRequest,
    BatchResponse,
    BatchResultItem,
)

# Pre-flight spend check
from shared_utilities.budget_guard import (
    BudgetDecision,
    BudgetExceededError,
    BudgetGuard,
    BudgetState,
)

# Cost facts: the one definition of the shape, and the only money arithmetic
from shared_utilities.cost import (
    COST_FACT_SCHEMA_VERSION,
    ComputeRate,
    CostDimension,
    CostFact,
    CostStatus,
    MediaRate,
    TokenRate,
    UnitRate,
    apply_compute_rate,
    apply_media_rate,
    apply_token_rate,
    apply_unit_rate,
    make_fact_id,
)

# Custom resource tags for runtime provisioners
from shared_utilities.custom_tags import (
    get_custom_resource_tags,
    merge_custom_tags,
)
from shared_utilities.dlq_events import (
    DlqEventState,
    build_dlq_event_item,
    dlq_event_key,
    group_key,
)

# Shared enums
from shared_utilities.dynamo_utils import strip_dynamo_keys
from shared_utilities.enums import (
    AssetStatus,
    PipelineDeploymentStatus,
    PipelineExecutionStatus,
)
from shared_utilities.error_taxonomy import (
    FailureClass,
    Retryability,
    Severity,
    classify,
)
from shared_utilities.event_constants import EventSources, EventTypes
from shared_utilities.events import (
    publish_detail,
    publish_event,
    publish_events,
    publish_realtime,
    validate_event_detail,
)
from shared_utilities.exception_handlers import register_exception_handlers
from shared_utilities.exceptions import ErrorCodes

# Canonical health vocabulary — the Python binding of contracts/health/health-bands.json.
from shared_utilities.health import (
    HealthBand,
    HealthCheck,
    HealthIssue,
    HealthResult,
    HealthSignals,
    HealthThresholds,
    Lifecycle,
    compute_health,
    resolve_band,
    resolve_lifecycle,
    rollup_subjects,
)
from shared_utilities.http_client import (
    HttpClient,
    HttpClientConfig,
    HttpResponse,
    RetryPolicy,
)
from shared_utilities.http_exceptions import (
    HttpBadRequestError,
    HttpClientError,
    HttpConflictError,
    HttpNetworkError,
    HttpNotFoundError,
    HttpServerError,
    HttpTimeoutError,
    HttpTooManyRequestsError,
    HttpUnauthorizedError,
    HttpUnexpectedError,
    classify_status_code,
)
from shared_utilities.id_utils import (
    is_valid_uuid,
    new_id,
    new_prefixed_id,
    new_short_id,
    new_sortable_id,
    validate_uuid,
)
from shared_utilities.identity_features import (
    ENV_FACES_AUTO_ACCEPT_MATCHES,
    ENV_FACES_CELEBRITY_NAMING_ENABLED,
    ENV_FACES_ENABLED,
    ENV_FACES_ENROLLMENT_ENABLED,
    ENV_FACES_SUGGESTION_ENABLED,
    ENV_FACES_UNATTENDED_IDENTITIES,
    ENV_ONNX_ENABLED,
    ENV_SHOTS_ENABLED,
    ENV_VOICES_ENROLLMENT_ENABLED,
    IDENTITY_FEATURE_ENV_VARS,
    feature_enabled,
)
from shared_utilities.jwt_claims import JWTClaims
from shared_utilities.message_parsers import parse_eventbridge_detail, parse_sqs_messages
from shared_utilities.middleware import api_middleware, background_middleware

# Base models for API request/response patterns
from shared_utilities.models import (
    AuditMixin,
    BaseRequest,
    BaseResponse,
    ErrorDetail,
    ErrorResponse,
    InternalModel,
    PaginatedRequest,
    PaginatedResponse,
    SourceManifestModel,
    TenantMixin,
    TimestampMixin,
)
from shared_utilities.origin_verify import (
    require_origin_verify,
    validate_origin_verify,
)
from shared_utilities.pagination import (
    decode_cursor,
    encode_cursor,
    paginated_response_dict,
    parse_page_size,
    validate_pagination_params,
)
from shared_utilities.request_context import get_request_context as get_current_context
from shared_utilities.request_context import require_tenant_id
from shared_utilities.resilience import CircuitBreaker as GeneralCircuitBreaker
from shared_utilities.resilience import (
    CircuitBreakerConfig,
    CircuitState,
    RetryConfig,
    calculate_backoff_delay,
    is_retryable_error,
    retry_with_backoff,
    with_retry,
)
from shared_utilities.resource_naming import (
    LAMBDA_FUNCTION_NAME_MAX_LENGTH,
    build_lambda_function_name,
    sanitize_lambda_function_name,
)
from shared_utilities.resource_ownership import (
    AUTHORITY_SCOPE_OWNED,
    AUTHORITY_SCOPE_TENANT,
    OriginType,
    OwnerType,
    ResourceOwnership,
)
from shared_utilities.resource_registry import (
    ResourceTypeSpec,
    get_resource_type_spec,
    register_resource_type,
    registered_resource_types,
)
from shared_utilities.resource_sharing import (
    CrossTenantShareError,
    OwnershipError,
    Principal,
    UnauthorizedOwnershipChange,
    compose_access,
    is_owner,
    owner_authority,
    share_with_team,
    share_with_user,
    transfer_ownership,
    unshare_team,
    unshare_user,
)
from shared_utilities.resource_sweeper import (
    ResourceDeleter,
    SweepResult,
    scan_runtime_resources,
    sweep_items,
    sweep_tables,
)
from shared_utilities.runtime_registry import (
    DELETION_ORDER,
    ResourceType,
    RuntimeResource,
    RuntimeResourceRegistry,
    build_resource_sk,
    build_tenant_pk,
    deletion_order_for,
)
from shared_utilities.satellite_client import (
    CircuitBreaker,
    CircuitBreakerState,
    call_primary_api,
)
from shared_utilities.service_urls import (
    ServicePaths,
    base_url_configured,
    get_base_url,
    service_url,
)
from shared_utilities.string_utils import (
    extract_file_extension,
    human_readable_size,
    mask_sensitive,
    normalize_tags,
    safe_json_serialize,
    sanitize_filename,
    slugify,
    truncate,
)
from shared_utilities.tenant_keys import (
    API_KEY_PREFIX,
    AUDIT_PREFIX,
    FAVORITE_PREFIX,
    GSI1_PERMISSION_SETS_PREFIX,
    GSI1_TEAMS_PREFIX,
    MEMBER_PREFIX,
    METADATA_SK,
    PERMISSION_SET_PREFIX,
    PROFILE_SK,
    SETTING_PREFIX,
    TEAM_PREFIX,
    TENANT_PREFIX,
    USER_PREFIX,
    api_key_keys,
    api_key_pk,
    audit_log_keys,
    extract_tenant_from_pk,
    permission_set_gsi1_keys,
    permission_set_keys,
    permission_set_pk,
    team_gsi1_keys,
    team_keys,
    team_member_keys,
    team_pk,
    tenant_pk,
    user_favorite_keys,
    user_pk,
    user_profile_keys,
    user_setting_keys,
)
from shared_utilities.time_utils import (
    duration_ms,
    epoch_ms,
    epoch_to_iso,
    from_iso,
    is_expired,
    iso_to_epoch,
    reverse_timestamp,
    to_iso,
    ttl_from_now,
    utc_iso,
    utc_now,
)

__all__ = [
    "API_KEY_PREFIX",
    "AUDIT_PREFIX",
    "AUTHORITY_SCOPE_OWNED",
    "AUTHORITY_SCOPE_TENANT",
    "COST_FACT_SCHEMA_VERSION",
    "DELETION_ORDER",
    "ENV_FACES_AUTO_ACCEPT_MATCHES",
    "ENV_FACES_CELEBRITY_NAMING_ENABLED",
    "ENV_FACES_ENABLED",
    "ENV_FACES_ENROLLMENT_ENABLED",
    "ENV_FACES_SUGGESTION_ENABLED",
    "ENV_FACES_UNATTENDED_IDENTITIES",
    "ENV_ONNX_ENABLED",
    "ENV_SHOTS_ENABLED",
    "ENV_VOICES_ENROLLMENT_ENABLED",
    "FAVORITE_PREFIX",
    "GSI1_PERMISSION_SETS_PREFIX",
    "GSI1_TEAMS_PREFIX",
    "IDENTITY_FEATURE_ENV_VARS",
    "LAMBDA_FUNCTION_NAME_MAX_LENGTH",
    "MEMBER_PREFIX",
    "METADATA_SK",
    "PERMISSION_SET_PREFIX",
    "PROFILE_SK",
    "SETTING_PREFIX",
    "TEAM_PREFIX",
    "TENANT_PREFIX",
    "USER_PREFIX",
    "ArchivalError",
    "ArchiveOutcome",
    "AssetStatus",
    "AuditMixin",
    "BaseRequest",
    "BaseResponse",
    "BatchRequest",
    "BatchResponse",
    "BatchResultItem",
    "BudgetDecision",
    "BudgetExceededError",
    "BudgetGuard",
    "BudgetState",
    "CircuitBreaker",
    "CircuitBreakerConfig",
    "CircuitBreakerState",
    "CircuitState",
    "ComputeRate",
    "CostDimension",
    "CostFact",
    "CostStatus",
    "CrossTenantShareError",
    "DlqEventState",
    "ErrorCodes",
    "ErrorDetail",
    "ErrorResponse",
    "EventSources",
    "EventTypes",
    "FailureClass",
    "GeneralCircuitBreaker",
    "HealthBand",
    "HealthCheck",
    "HealthIssue",
    "HealthResult",
    "HealthSignals",
    "HealthThresholds",
    "HttpBadRequestError",
    "HttpClient",
    "HttpClientConfig",
    "HttpClientError",
    "HttpConflictError",
    "HttpNetworkError",
    "HttpNotFoundError",
    "HttpResponse",
    "HttpServerError",
    "HttpTimeoutError",
    "HttpTooManyRequestsError",
    "HttpUnauthorizedError",
    "HttpUnexpectedError",
    "InternalModel",
    "JWTClaims",
    "Lifecycle",
    "MediaRate",
    "OriginType",
    "OwnerType",
    "OwnershipError",
    "PaginatedRequest",
    "PaginatedResponse",
    "PipelineDeploymentStatus",
    "PipelineExecutionStatus",
    "Principal",
    "ResourceDeleter",
    "ResourceOwnership",
    "ResourceType",
    "ResourceTypeSpec",
    "RetryConfig",
    "RetryPolicy",
    "Retryability",
    "RuntimeResource",
    "RuntimeResourceRegistry",
    "ServicePaths",
    "Severity",
    "SourceManifestModel",
    "SweepResult",
    "TenantMixin",
    "TimestampMixin",
    "TokenRate",
    "UnauthorizedOwnershipChange",
    "UnitRate",
    "__version__",
    "api_key_keys",
    "api_key_pk",
    "api_middleware",
    "apply_compute_rate",
    "apply_media_rate",
    "apply_token_rate",
    "apply_unit_rate",
    "archive_expired_record",
    "audit_log_keys",
    "background_middleware",
    "base_url_configured",
    "build_dlq_event_item",
    "build_lambda_function_name",
    "build_resource_sk",
    "build_tenant_pk",
    "calculate_backoff_delay",
    "call_primary_api",
    "classify",
    "classify_status_code",
    "compose_access",
    "compute_health",
    "decode_cursor",
    "deletion_order_for",
    "dlq_event_key",
    "duration_ms",
    "encode_cursor",
    "epoch_ms",
    "epoch_to_iso",
    "error_response",
    "extract_file_extension",
    "extract_tenant_from_pk",
    "feature_enabled",
    "from_iso",
    "get_base_url",
    "get_client_ip",
    "get_current_context",
    "get_custom_resource_tags",
    "get_header",
    "get_jwt_claims",
    "get_resource_type_spec",
    "get_tenant_id",
    "get_tenant_id_from_context",
    "get_user_id",
    "get_user_id_from_context",
    "group_key",
    "human_readable_size",
    "is_expired",
    "is_owner",
    "is_retryable_error",
    "is_valid_uuid",
    "iso_to_epoch",
    "json_response",
    "make_fact_id",
    "mask_sensitive",
    "merge_custom_tags",
    "new_id",
    "new_prefixed_id",
    "new_short_id",
    "new_sortable_id",
    "no_content_response",
    "normalize_tags",
    "owner_authority",
    "paginated_response",
    "paginated_response_dict",
    "parse_eventbridge_detail",
    "parse_page_size",
    "parse_request_body",
    "parse_sqs_messages",
    "permission_set_gsi1_keys",
    "permission_set_keys",
    "permission_set_pk",
    "process_expiry_batch",
    "publish_detail",
    "publish_event",
    "publish_events",
    "publish_realtime",
    "register_exception_handlers",
    "register_resource_type",
    "registered_resource_types",
    "require_origin_verify",
    "require_tenant_id",
    "resolve_band",
    "resolve_lifecycle",
    "retry_with_backoff",
    "reverse_timestamp",
    "rollup_subjects",
    "safe_json_serialize",
    "sanitize_filename",
    "sanitize_lambda_function_name",
    "scan_runtime_resources",
    "service_url",
    "share_with_team",
    "share_with_user",
    "slugify",
    "strip_dynamo_keys",
    "sweep_items",
    "sweep_tables",
    "team_gsi1_keys",
    "team_keys",
    "team_member_keys",
    "team_pk",
    "tenant_pk",
    "to_camel_case_dict",
    "to_iso",
    "transfer_ownership",
    "truncate",
    "ttl_from_now",
    "unshare_team",
    "unshare_user",
    "user_favorite_keys",
    "user_pk",
    "user_profile_keys",
    "user_setting_keys",
    "utc_iso",
    "utc_now",
    "validate_event_detail",
    "validate_origin_verify",
    "validate_pagination_params",
    "validate_uuid",
    "with_retry",
]
