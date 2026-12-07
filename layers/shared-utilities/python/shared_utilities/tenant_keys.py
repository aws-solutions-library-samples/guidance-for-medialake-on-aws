"""Tenant-scoped DynamoDB key generation as pure functions.

Replaces the class-based TenantKeyBuilder with stateless functions
where tenant_id is always the first argument.

Usage:
    from shared_utilities.tenant_keys import team_keys, extract_tenant_from_pk

    pk, sk = team_keys("tenant-123", "content-team")
    # pk == "TENANT#tenant-123#TEAM#content-team", sk == "METADATA"

    tid = extract_tenant_from_pk(pk)  # "tenant-123"
"""

from shared_utilities.exceptions import ValidationError

# Key prefixes
TENANT_PREFIX: str = "TENANT#"
TEAM_PREFIX: str = "TEAM#"
USER_PREFIX: str = "USER#"
PERMISSION_SET_PREFIX: str = "PS#"
API_KEY_PREFIX: str = "APIKEY#"
AUDIT_PREFIX: str = "AUDIT#"
MEMBER_PREFIX: str = "MEMBER#"
METADATA_SK: str = "METADATA"
PROFILE_SK: str = "PROFILE"
SETTING_PREFIX: str = "SETTING#"
FAVORITE_PREFIX: str = "FAV#"
GSI1_TEAMS_PREFIX: str = "TEAMS"
GSI1_PERMISSION_SETS_PREFIX: str = "PERMISSION_SETS"


def _validate_tenant_id(tenant_id: str) -> None:
    """Validate that tenant_id is non-empty."""
    if not tenant_id:
        raise ValidationError("Tenant ID is required", field="tenantId")


def _tenant_prefix(tenant_id: str) -> str:
    """Build the tenant prefix for partition keys."""
    return f"{TENANT_PREFIX}{tenant_id}"


def tenant_pk(tenant_id: str) -> str:
    """Generate the bare tenant partition key.

    For records that live directly under the tenant partition and are
    distinguished by their sort key (``PK=TENANT#{tenantId}``, ``SK=...``).

    Raises:
        ValidationError: if ``tenant_id`` is empty.
    """
    _validate_tenant_id(tenant_id)
    return _tenant_prefix(tenant_id)


# --- Team keys ---


def team_pk(tenant_id: str, team_id: str) -> str:
    """Generate partition key for a team.

    Args:
        tenant_id: Tenant identifier.
        team_id: Team identifier.

    Returns:
        PK in format ``TENANT#{tenantId}#TEAM#{teamId}``.
    """
    _validate_tenant_id(tenant_id)
    return f"{_tenant_prefix(tenant_id)}#{TEAM_PREFIX}{team_id}"


def team_keys(tenant_id: str, team_id: str) -> tuple[str, str]:
    """Generate PK and SK for team metadata.

    Args:
        tenant_id: Tenant identifier.
        team_id: Team identifier.

    Returns:
        Tuple of (partition_key, sort_key).
    """
    return team_pk(tenant_id, team_id), METADATA_SK


def team_member_keys(tenant_id: str, team_id: str, user_id: str) -> tuple[str, str]:
    """Generate PK and SK for a team member.

    Args:
        tenant_id: Tenant identifier.
        team_id: Team identifier.
        user_id: User identifier.

    Returns:
        Tuple of (partition_key, sort_key).
    """
    return team_pk(tenant_id, team_id), f"{MEMBER_PREFIX}{user_id}"


def team_gsi1_keys(tenant_id: str, team_id: str) -> tuple[str, str]:
    """Generate GSI1 keys for listing teams.

    Args:
        tenant_id: Tenant identifier.
        team_id: Team identifier.

    Returns:
        Tuple of (GSI1PK, GSI1SK).
    """
    _validate_tenant_id(tenant_id)
    return (
        f"{_tenant_prefix(tenant_id)}#{GSI1_TEAMS_PREFIX}",
        f"{TEAM_PREFIX}{team_id}",
    )


# --- User keys ---


def user_pk(tenant_id: str, user_id: str) -> str:
    """Generate partition key for a user.

    Args:
        tenant_id: Tenant identifier.
        user_id: User identifier.

    Returns:
        PK in format ``TENANT#{tenantId}#USER#{userId}``.
    """
    _validate_tenant_id(tenant_id)
    return f"{_tenant_prefix(tenant_id)}#{USER_PREFIX}{user_id}"


def user_profile_keys(tenant_id: str, user_id: str) -> tuple[str, str]:
    """Generate PK and SK for user profile.

    Args:
        tenant_id: Tenant identifier.
        user_id: User identifier.

    Returns:
        Tuple of (partition_key, sort_key).
    """
    return user_pk(tenant_id, user_id), PROFILE_SK


def user_setting_keys(tenant_id: str, user_id: str, namespace: str, key: str) -> tuple[str, str]:
    """Generate PK and SK for a user setting.

    Args:
        tenant_id: Tenant identifier.
        user_id: User identifier.
        namespace: Setting namespace.
        key: Setting key.

    Returns:
        Tuple of (partition_key, sort_key).
    """
    return user_pk(tenant_id, user_id), f"{SETTING_PREFIX}{namespace}#{key}"


def user_favorite_keys(
    tenant_id: str, user_id: str, item_type: str, reverse_timestamp: str
) -> tuple[str, str]:
    """Generate PK and SK for a user favorite.

    Args:
        tenant_id: Tenant identifier.
        user_id: User identifier.
        item_type: Type of favorited item.
        reverse_timestamp: Reverse timestamp for ordering.

    Returns:
        Tuple of (partition_key, sort_key).
    """
    return user_pk(tenant_id, user_id), f"{FAVORITE_PREFIX}{item_type}#{reverse_timestamp}"


# --- Permission set keys ---


def permission_set_pk(tenant_id: str, ps_id: str) -> str:
    """Generate partition key for a permission set.

    Args:
        tenant_id: Tenant identifier.
        ps_id: Permission set identifier.

    Returns:
        PK in format ``TENANT#{tenantId}#PS#{psId}``.
    """
    _validate_tenant_id(tenant_id)
    return f"{_tenant_prefix(tenant_id)}#{PERMISSION_SET_PREFIX}{ps_id}"


def permission_set_keys(tenant_id: str, ps_id: str) -> tuple[str, str]:
    """Generate PK and SK for permission set metadata.

    Args:
        tenant_id: Tenant identifier.
        ps_id: Permission set identifier.

    Returns:
        Tuple of (partition_key, sort_key).
    """
    return permission_set_pk(tenant_id, ps_id), METADATA_SK


def permission_set_gsi1_keys(tenant_id: str, ps_id: str) -> tuple[str, str]:
    """Generate GSI1 keys for listing permission sets.

    Args:
        tenant_id: Tenant identifier.
        ps_id: Permission set identifier.

    Returns:
        Tuple of (GSI1PK, GSI1SK).
    """
    _validate_tenant_id(tenant_id)
    return (
        f"{_tenant_prefix(tenant_id)}#{GSI1_PERMISSION_SETS_PREFIX}",
        f"{PERMISSION_SET_PREFIX}{ps_id}",
    )


# --- API key keys ---


def api_key_pk(tenant_id: str, key_id: str) -> str:
    """Generate partition key for an API key.

    Args:
        tenant_id: Tenant identifier.
        key_id: API key identifier.

    Returns:
        PK in format ``TENANT#{tenantId}#APIKEY#{keyId}``.
    """
    _validate_tenant_id(tenant_id)
    return f"{_tenant_prefix(tenant_id)}#{API_KEY_PREFIX}{key_id}"


def api_key_keys(tenant_id: str, key_id: str) -> tuple[str, str]:
    """Generate PK and SK for API key metadata.

    Args:
        tenant_id: Tenant identifier.
        key_id: API key identifier.

    Returns:
        Tuple of (partition_key, sort_key).
    """
    return api_key_pk(tenant_id, key_id), METADATA_SK


# --- Audit log keys ---


def audit_log_keys(tenant_id: str, date: str, timestamp_event_id: str) -> tuple[str, str]:
    """Generate PK and SK for an audit log entry.

    Args:
        tenant_id: Tenant identifier.
        date: Date in YYYY-MM-DD format.
        timestamp_event_id: Combined timestamp and event ID.

    Returns:
        Tuple of (partition_key, sort_key).
    """
    _validate_tenant_id(tenant_id)
    return (
        f"{_tenant_prefix(tenant_id)}#{AUDIT_PREFIX}{date}",
        timestamp_event_id,
    )


# --- Webhook keys (webhooks domain) ---

WEBHOOK_ENDPOINT_PREFIX: str = "WHENDPOINT#"
WEBHOOK_DELIVERY_PREFIX: str = "WHDELIVERY#"
WEBHOOK_REJECTION_PREFIX: str = "WHREJECT#"
WEBHOOK_SETTINGS_SK: str = "WHSETTINGS"
#: The ONE webhook key that is not tenant-partitioned: the ingress resolves an
#: endpoint id to its tenant before it knows the tenant. It holds the tenant id and
#: nothing else; pinned by ``backend/tests/webhooks/test_infra.py``.
WEBHOOK_ROUTE_PREFIX: str = "WHROUTE#"
WEBHOOK_ROUTE_SK: str = "ROUTE"


def webhook_endpoint_keys(tenant_id: str, endpoint_id: str) -> tuple[str, str]:
    """PK/SK of a webhook endpoint's full (tenant-partitioned) record."""
    _validate_tenant_id(tenant_id)
    return _tenant_prefix(tenant_id), f"{WEBHOOK_ENDPOINT_PREFIX}{endpoint_id}"


def webhook_settings_keys(tenant_id: str) -> tuple[str, str]:
    """PK/SK of a tenant's webhook settings."""
    _validate_tenant_id(tenant_id)
    return _tenant_prefix(tenant_id), WEBHOOK_SETTINGS_SK


def webhook_delivery_keys(tenant_id: str, endpoint_id: str, dedupe_key: str) -> tuple[str, str]:
    """PK/SK of one delivery (dedupe claim + delivery log entry) on an endpoint."""
    _validate_tenant_id(tenant_id)
    return (
        f"{_tenant_prefix(tenant_id)}#{WEBHOOK_ENDPOINT_PREFIX}{endpoint_id}",
        f"{WEBHOOK_DELIVERY_PREFIX}{dedupe_key}",
    )


def webhook_rejection_keys(tenant_id: str, endpoint_id: str, sort_suffix: str) -> tuple[str, str]:
    """PK/SK of a refused request's log entry (same partition as deliveries)."""
    _validate_tenant_id(tenant_id)
    return (
        f"{_tenant_prefix(tenant_id)}#{WEBHOOK_ENDPOINT_PREFIX}{endpoint_id}",
        f"{WEBHOOK_REJECTION_PREFIX}{sort_suffix}",
    )


def webhook_pipeline_gsi1_keys(
    tenant_id: str, pipeline_id: str, endpoint_id: str
) -> tuple[str, str]:
    """GSI1 keys indexing a webhook endpoint under the pipeline it targets."""
    _validate_tenant_id(tenant_id)
    return (
        f"{_tenant_prefix(tenant_id)}#WHPIPELINE#{pipeline_id}",
        f"{WEBHOOK_ENDPOINT_PREFIX}{endpoint_id}",
    )


def webhook_connector_gsi1_keys(
    tenant_id: str, connector_id: str, endpoint_id: str
) -> tuple[str, str]:
    """GSI1 keys indexing a connector endpoint under the connector it feeds.

    One non-revoked connector endpoint per connector: the connectors service's create is
    idempotent through this index.
    """
    _validate_tenant_id(tenant_id)
    if not connector_id:
        raise ValidationError("Connector ID is required", field="connectorId")
    return (
        f"{_tenant_prefix(tenant_id)}#WHCONNECTOR#{connector_id}",
        f"{WEBHOOK_ENDPOINT_PREFIX}{endpoint_id}",
    )


def webhook_log_gsi2_keys(
    tenant_id: str, endpoint_id: str, at: int, sort_suffix: str
) -> tuple[str, str]:
    """GSI2 keys ordering an endpoint's deliveries and rejections by time."""
    _validate_tenant_id(tenant_id)
    return (
        f"{_tenant_prefix(tenant_id)}#{WEBHOOK_ENDPOINT_PREFIX}{endpoint_id}",
        f"{at:012d}#{sort_suffix}",
    )


def webhook_execution_keys(tenant_id: str, execution_id: str) -> tuple[str, str]:
    """Pointer from a pre-minted execution id to the delivery that requested it."""
    _validate_tenant_id(tenant_id)
    return _tenant_prefix(tenant_id), f"WHEXEC#{execution_id}"


def webhook_route_keys(endpoint_id: str) -> tuple[str, str]:
    """PK/SK of the endpoint-id → tenant routing record. See WEBHOOK_ROUTE_PREFIX."""
    if not endpoint_id:
        raise ValidationError("Endpoint ID is required", field="endpointId")
    return f"{WEBHOOK_ROUTE_PREFIX}{endpoint_id}", WEBHOOK_ROUTE_SK


# --- Extraction ---


def extract_tenant_from_pk(pk: str) -> str | None:
    """Extract tenant ID from a partition key.

    Args:
        pk: Partition key in format ``TENANT#{tenantId}#...``

    Returns:
        Tenant ID string, or ``None`` if the PK is invalid.
    """
    if not pk or not pk.startswith(TENANT_PREFIX):
        return None

    remainder = pk[len(TENANT_PREFIX) :]
    parts = remainder.split("#", 1)
    return parts[0] if parts and parts[0] else None


# ---------------------------------------------------------------------------
# Agent Fabric keys (run tombstone, the
# ERASED# erasure marker). The run row's key is fixed by the contract
# (``TENANT#{tenantId}#RUN#{runId}``, SK ``META``); run-scoped records share
# that partition. Session/message/idempotency/outbox/registry rows carry their
# own tenant partition. Every helper refuses a missing/empty tenant.
# ---------------------------------------------------------------------------

RUN_PREFIX: str = "RUN#"
RUN_META_SK: str = "META"
SESSION_PREFIX: str = "SESSION#"
MESSAGE_PREFIX: str = "MSG#"
INTERRUPT_PREFIX: str = "INTERRUPT#"
ACTION_PREFIX: str = "ACTION#"
IDEMPOTENCY_PREFIX: str = "IDEMPOTENCY#"
OUTBOX_PREFIX: str = "OUTBOX#"
TOMBSTONE_SK: str = "TOMBSTONE"
ERASED_PREFIX: str = "ERASED#"
REGISTRY_PREFIX: str = "REG#"


def run_pk(tenant_id: str, run_id: str) -> str:
    """Partition key for a run row (``base_key``).

    Returns ``TENANT#{tenantId}#RUN#{runId}``. This is the one run key the
    contract fixes; run-scoped records (interrupts, actions, the tombstone)
    share this partition.
    """
    _validate_tenant_id(tenant_id)
    return f"{_tenant_prefix(tenant_id)}#{RUN_PREFIX}{run_id}"


def run_keys(tenant_id: str, run_id: str) -> tuple[str, str]:
    """PK and SK (``META``) for a run row (``base_key``)."""
    return run_pk(tenant_id, run_id), RUN_META_SK


def validate_tenant_pk(pk: str) -> str:
    """Validate a tenant partition key and return its tenant id.

    A well-formed key is ``TENANT#{tenantId}[#...]`` with a non-empty tenant id.

    Raises:
        ValidationError: If *pk* is empty or does not carry a tenant id.
    """
    tenant_id = extract_tenant_from_pk(pk)
    if not tenant_id:
        raise ValidationError(f"Partition key {pk!r} is not a valid tenant key", field="PK")
    return tenant_id


def session_keys(tenant_id: str, session_id: str) -> tuple[str, str]:
    """PK and SK for a chat session (grouped under the user's tenant partition)."""
    _validate_tenant_id(tenant_id)
    return f"{_tenant_prefix(tenant_id)}#{SESSION_PREFIX}{session_id}", METADATA_SK


def message_keys(tenant_id: str, session_id: str, message_id: str) -> tuple[str, str]:
    """PK and SK for a canonical message under a session."""
    _validate_tenant_id(tenant_id)
    return (
        f"{_tenant_prefix(tenant_id)}#{SESSION_PREFIX}{session_id}",
        f"{MESSAGE_PREFIX}{message_id}",
    )


def interrupt_keys(tenant_id: str, run_id: str, interrupt_id: str) -> tuple[str, str]:
    """PK and SK for a run interrupt (grouped under the run's partition)."""
    return run_pk(tenant_id, run_id), f"{INTERRUPT_PREFIX}{interrupt_id}"


def action_keys(tenant_id: str, run_id: str, action_id: str) -> tuple[str, str]:
    """PK and SK for a run action (grouped under the run's partition)."""
    return run_pk(tenant_id, run_id), f"{ACTION_PREFIX}{action_id}"


def idempotency_keys(tenant_id: str, idempotency_key: str) -> tuple[str, str]:
    """PK and SK for an idempotency-ledger record."""
    _validate_tenant_id(tenant_id)
    return (
        f"{_tenant_prefix(tenant_id)}#{IDEMPOTENCY_PREFIX}{idempotency_key}",
        METADATA_SK,
    )


def outbox_keys(tenant_id: str, event_id: str) -> tuple[str, str]:
    """PK and SK for a transactional-outbox record."""
    _validate_tenant_id(tenant_id)
    return f"{_tenant_prefix(tenant_id)}", f"{OUTBOX_PREFIX}{event_id}"


def run_tombstone_keys(tenant_id: str, run_id: str) -> tuple[str, str]:
    """PK and SK for a run tombstone.

    The tombstone is grouped under the run's partition and records the
    retention value that was in force; it holds no content.
    """
    return run_pk(tenant_id, run_id), TOMBSTONE_SK


def erased_marker_keys(tenant_id: str) -> tuple[str, str]:
    """PK and SK for a tenant's ``ERASED#`` run-data erasure marker.

    The run archiver skips a tenant whose marker stands.
    """
    _validate_tenant_id(tenant_id)
    return f"{_tenant_prefix(tenant_id)}", f"{ERASED_PREFIX}agents"


def registry_keys(tenant_id: str, registry: str, entity_id: str) -> tuple[str, str]:
    """PK and SK for a registry row (agents, skills, model profiles, ...)."""
    _validate_tenant_id(tenant_id)
    return (
        f"{_tenant_prefix(tenant_id)}#{REGISTRY_PREFIX}{registry}",
        entity_id,
    )
