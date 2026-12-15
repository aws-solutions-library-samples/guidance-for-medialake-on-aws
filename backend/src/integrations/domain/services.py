"""Integration Service domain service — pure Python, no AWS imports.

Orchestrates create, update, delete, rotate, test, and resolve operations.
All AWS interactions go through injected adapters (repository, secrets_gateway,
event_publisher).

Requirements: 1.1, 1.2, 1.3, 1.5, 3.1, 3.2, 3.3, 4.1, 4.2, 5.1, 5.2, 5.3,
              5.4, 6.1, 6.2, 7.1, 7.2, 7.3, 7.4, 7.5, 8.1, 8.2, 8.3, 8.4,
              16.1, 16.2, 16.3
"""

from __future__ import annotations

import contextlib
import time
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger

from shared_utilities import ttl_from_now

from .events import (
    CredentialRotated,
    IntegrationCreated,
    IntegrationDeleted,
    IntegrationUpdated,
)
from .integration_name import derive_integration_name
from .models import (
    AuditAction,
    ConnectionTestResult,
    HealthStatus,
    HealthStatusLevel,
    Integration,
    IntegrationAuditRecord,
    IntegrationStatus,
    ResolvedCredential,
    RotationResult,
    schedule_rotation,
)
from .oauth_providers import REFRESH_SCHEDULE_ATTRIBUTES
from .probes import (
    PROBE_BUDGET_SECONDS,
    CheckName,
    CheckStatus,
    ProbeCheck,
    ProbeExpectations,
    ProbeKey,
    ProbeOutcome,
    ProbeReason,
    ProbeRegistry,
)
from .validation import (
    OAUTH_TOKEN_FIELDS,
    checked_credentials,
    normalize_allowed_hosts,
    normalize_node_types,
    validate_type_auth_method,
)

# --- Custom Exceptions ---


class LimitExceededError(Exception):
    """Raised when the tenant integration limit (500) is reached."""

    def __init__(self, message: str = "Integration limit reached") -> None:
        self.message = message
        super().__init__(self.message)


class IntegrationNameConflictError(Exception):
    """Raised when an integration name already exists for the tenant."""

    def __init__(self, name: str) -> None:
        self.name = name
        super().__init__(f"Integration name already exists: {name}")


class IntegrationNotFoundError(Exception):
    """Raised when an integration does not exist."""

    def __init__(self, integration_id: str) -> None:
        self.integration_id = integration_id
        super().__init__(f"Integration not found: {integration_id}")


class IntegrationNotActiveError(Exception):
    """Raised when an integration is not in active status."""

    def __init__(self, integration_id: str) -> None:
        self.integration_id = integration_id
        super().__init__(f"Integration is not active: {integration_id}")


def _parse_timestamp(value: Any) -> datetime | None:
    """A stored ISO timestamp (or datetime) as an aware datetime, else ``None``."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return None


def _stored_last_rotated_at(record: dict[str, Any]) -> datetime | None:
    config = record.get("rotation_config")
    if isinstance(config, dict):
        return _parse_timestamp(config.get("last_rotated_at"))
    return None


class RotationInProgressError(Exception):
    """Raised when a rotation is already in progress for the integration."""

    def __init__(self, integration_id: str) -> None:
        self.integration_id = integration_id
        super().__init__(f"Rotation already in progress: {integration_id}")


# --- Constants ---

MAX_INTEGRATIONS_PER_TENANT = 500

#: Statuses a consumer may resolve to a secret ARN.
#:
#: ``rotating`` is included on purpose. The ARN never changes across a rotation and
#: ``AWSCURRENT`` always holds a complete value (the old one until the write lands,
#: the new one after), so a caller resolving mid-rotation gets a working credential
#: either way. Excluding it turned a sub-second window into failed deploys and model
#: calls — and a rotation that died holding the lock (a Lambda timeout) left the
#: integration unresolvable until someone rotated it again.
RESOLVABLE_STATUSES = frozenset({IntegrationStatus.ACTIVE.value, IntegrationStatus.ROTATING.value})


def _resolvable(status: Any) -> bool:
    return str(getattr(status, "value", status) or "") in RESOLVABLE_STATUSES


#: Aligned to the node-side cache window (warm-container lifetime).
#: A revoked or rotated credential therefore remains usable for at most this
#: long from a warm caller; rotation additionally busts the cache explicitly.
CACHE_TTL_SECONDS = 15 * 60
AUDIT_TTL_DAYS = 180

# Module-level in-memory credential cache (per Lambda instance)
# Key: "{tenant_id}:{identifier}" → Value: (ResolvedCredential, expiry_time)
_credential_cache: dict[str, tuple[ResolvedCredential, float]] = {}


def _compute_ttl(days: int = AUDIT_TTL_DAYS) -> int:
    """Compute epoch-seconds TTL for audit records using shared_utilities."""
    return ttl_from_now(days=days)


logger = Logger(child=True)


def _probe_key(record: dict) -> ProbeKey:
    return ProbeKey(provider=str(record.get("provider") or ""), type=str(record.get("type") or ""))


def _performed_by(ctx: Any) -> str:
    """The audit actor: the user, or ``service:{principal}`` for a service caller."""
    if getattr(ctx, "is_service", False):
        return f"service:{getattr(ctx, 'principal_id', None) or 'unknown'}"
    return getattr(ctx, "user_id", None) or "unknown"


def invalidate_credential_cache(tenant_id: str, integration_id: str) -> None:
    """Bust cache entries for a specific integration on rotation events."""
    keys_to_remove = []
    for key, (cached_result, _expiry) in _credential_cache.items():
        if key.startswith(f"{tenant_id}:") and cached_result.integration_id == integration_id:
            keys_to_remove.append(key)
    for key in keys_to_remove:
        del _credential_cache[key]


# --- Health Status Computation ---


def compute_health_status(
    success_count_24h: int,
    failure_count_24h: int,
    last_successful_use_at: datetime | None = None,
    last_failure_at: datetime | None = None,
) -> HealthStatus:
    """Compute integration health from usage-derived audit data.

    Health is NOT determined by active probes — it is derived from
    credential access success/failure records in the audit log.

    """
    total = success_count_24h + failure_count_24h

    if total == 0:
        return HealthStatus(status=HealthStatusLevel.UNKNOWN)

    error_rate = failure_count_24h / total

    if error_rate > 0.20:
        status = HealthStatusLevel.ERROR
    elif error_rate >= 0.05:
        status = HealthStatusLevel.DEGRADED
    else:
        # Check for staleness: no successful use in 24h
        if last_successful_use_at is None:
            status = HealthStatusLevel.DEGRADED
        else:
            status = HealthStatusLevel.HEALTHY

    return HealthStatus(
        status=status,
        last_successful_use_at=last_successful_use_at,
        last_failure_at=last_failure_at,
        success_count_24h=success_count_24h,
        failure_count_24h=failure_count_24h,
        error_rate_24h=round(error_rate, 4),
    )


# --- Integration Service ---


class IntegrationService:
    """Domain service — pure Python, no AWS imports.

    Orchestrates integration lifecycle operations using injected adapters.
    """

    def __init__(
        self,
        repository: Any,
        secrets_gateway: Any,
        event_publisher: Any,
        *,
        id_generator: Any = None,
        probes: ProbeRegistry | None = None,
    ) -> None:
        self.repository = repository
        self.secrets_gateway = secrets_gateway
        self.event_publisher = event_publisher
        #: Connection probes by provider; the API handler passes the registered set.
        self.probes = probes or ProbeRegistry()
        # Allow injecting ID generator for testability; default to shared_utilities.new_id
        if id_generator is not None:
            self._new_id = id_generator
        else:
            from shared_utilities import new_id

            self._new_id = new_id

    # ------------------------------------------------------------------
    # Create
    # ------------------------------------------------------------------

    def create_integration(self, ctx: Any, request: Any) -> Integration:
        """Validate, store credentials, create record, publish event."""
        # Validate auth method + credentials schema match
        validate_type_auth_method(request.type, request.auth_method)
        credentials = checked_credentials(
            getattr(request, "provider", None), request.auth_method, request.credentials
        )
        # Before anything is written: a bad host must not leave a stored secret behind.
        node_types = normalize_node_types(getattr(request, "node_types", None))
        allowed_hosts = normalize_allowed_hosts(getattr(request, "allowed_hosts", None))

        # Check tenant integration limit
        count = self.repository.count_by_tenant(ctx.tenant_id)
        if count >= MAX_INTEGRATIONS_PER_TENANT:
            raise LimitExceededError("Integration limit reached (500)")

        # Settle the technical name, unique per tenant.
        #
        # An explicit name is the caller's choice and a collision is their error
        # (409). A name the UI did not send is derived from the friendly name and
        # suffixed until it is free: the person only ever typed one label, so a
        # collision is ours to resolve, not theirs to retype.
        requested_name = (getattr(request, "name", "") or "").strip()
        if requested_name:
            existing = self.repository.get_by_name(ctx.tenant_id, requested_name)
            if existing is not None:
                raise IntegrationNameConflictError(requested_name)
            name = requested_name
        else:
            name = derive_integration_name(
                request.display_name,
                lambda candidate: self.repository.get_by_name(ctx.tenant_id, candidate) is not None,
            )

        # Store credentials in Secrets Manager
        integration_id = self._new_id()
        secret_arn = self.secrets_gateway.create_secret(
            tenant_id=ctx.tenant_id,
            integration_id=integration_id,
            credentials=credentials,
            integration_type=str(request.type),
            # Lets a grant that cannot name integration ids be narrowed to one
            # provider's secrets (the live-source pipeline role).
            integration_provider=str(request.provider or "") or None,
        )

        # Create DynamoDB record
        now = datetime.now(UTC)
        integration = Integration(
            tenant_id=ctx.tenant_id,
            integration_id=integration_id,
            name=name,
            display_name=getattr(request, "display_name", ""),
            description=getattr(request, "description", ""),
            type=request.type,
            provider=getattr(request, "provider", None),
            auth_method=request.auth_method,
            secret_arn=secret_arn,
            secret_version="v1",
            tags=getattr(request, "tags", []),
            node_types=node_types,
            allowed_hosts=allowed_hosts,
            status=IntegrationStatus.ACTIVE,
            health=HealthStatus(status=HealthStatusLevel.UNKNOWN),
            # The schedule's dates are server-owned: due one interval after creation.
            rotation_config=schedule_rotation(
                getattr(request, "rotation_config", None), last_rotated_at=None, anchor=now
            ),
            owner=ctx.user_id,
            created_by=ctx.user_id,
            version=1,
            created_at=now,
            updated_at=now,
        )
        self.repository.create(integration)

        # Publish domain event
        self._publish_event(
            IntegrationCreated(
                tenant_id=ctx.tenant_id,
                integration_id=integration_id,
                integration_name=name,
                type=request.type.value if hasattr(request.type, "value") else str(request.type),
                auth_method=(
                    request.auth_method.value
                    if hasattr(request.auth_method, "value")
                    else str(request.auth_method)
                ),
                performed_by=ctx.user_id,
                occurred_at=now,
            )
        )

        # Create audit record
        self.repository.create_audit_record(
            IntegrationAuditRecord(
                tenant_id=ctx.tenant_id,
                audit_id=self._new_id(),
                integration_id=integration_id,
                action=AuditAction.INTEGRATION_CREATED,
                performed_by=ctx.user_id,
                result="success",
                timestamp=now,
                ttl=_compute_ttl(),
            )
        )

        return integration

    # ------------------------------------------------------------------
    # Update
    # ------------------------------------------------------------------

    def update_integration(self, ctx: Any, integration_id: str, request: Any) -> dict:
        """Update metadata and/or credentials with optimistic locking.

        A credential change is a ROTATION and goes through :meth:`rotate_credentials`,
        after the version check has passed. It used to write the new secret FIRST and
        check the version second: measured on a test deployment, a PATCH with a stale version
        returned 409 CONFLICT and the key had changed anyway — with no audit row, no
        ``CredentialRotated`` event, a stale ``secret_version`` and a warm credential
        cache. A refused request must change nothing.

        """
        # Get current integration. A soft-deleted one does not exist to a
        # caller, exactly as GET treats it.
        record = self.repository.get_by_id(ctx.tenant_id, integration_id)
        if record is None or record.get("status") == IntegrationStatus.DELETED.value:
            raise IntegrationNotFoundError(integration_id)

        auth_method = record.get("auth_method")

        # Validate credentials if provided — before anything is written.
        if request.credentials is not None:
            from .models import AuthMethod as AuthMethodEnum

            am = AuthMethodEnum(auth_method) if isinstance(auth_method, str) else auth_method
            checked_credentials(record.get("provider"), am, request.credentials)

        # Build update dict
        updates: dict[str, Any] = {}
        changed_fields: list[str] = []

        if request.display_name is not None:
            updates["display_name"] = request.display_name
            changed_fields.append("display_name")
        if request.description is not None:
            updates["description"] = request.description
            changed_fields.append("description")
        if request.tags is not None:
            updates["tags"] = request.tags
            changed_fields.append("tags")
        if getattr(request, "node_types", None) is not None:
            updates["node_types"] = normalize_node_types(request.node_types)
            changed_fields.append("node_types")
        if getattr(request, "allowed_hosts", None) is not None:
            updates["allowed_hosts"] = normalize_allowed_hosts(request.allowed_hosts)
            changed_fields.append("allowed_hosts")
        if request.rotation_config is not None:
            updates["rotation_config"] = schedule_rotation(
                request.rotation_config,
                last_rotated_at=_stored_last_rotated_at(record),
                anchor=_parse_timestamp(record.get("created_at")) or datetime.now(UTC),
            )
            changed_fields.append("rotation_config")
        if request.credentials is not None:
            changed_fields.append("credentials")

        # Update DDB with optimistic locking. This IS the version check, so it
        # runs even when only credentials changed (an empty update still bumps the
        # version and fails on a stale one).
        updated = self.repository.update(
            tenant_id=ctx.tenant_id,
            integration_id=integration_id,
            updates=updates,
            expected_version=request.version,
        )
        if {"node_types", "allowed_hosts"} & set(updates):
            # Who may bind it and where it may go are part of the resolve answer;
            # a cached one would let the next deploy use the old rules.
            invalidate_credential_cache(ctx.tenant_id, integration_id)

        # The credential change, now that the request has been accepted —
        # through the rotation path, so it is locked, audited, evented, recorded in
        # ``secret_version`` and flushes the credential cache like any rotation.
        if request.credentials is not None:
            self.rotate_credentials(ctx, integration_id, request.credentials)
            updated = self.repository.get_by_id(ctx.tenant_id, integration_id) or updated

        # Publish event
        now = datetime.now(UTC)
        self._publish_event(
            IntegrationUpdated(
                tenant_id=ctx.tenant_id,
                integration_id=integration_id,
                integration_name=record.get("name", ""),
                changed_fields=changed_fields,
                performed_by=ctx.user_id,
                occurred_at=now,
            )
        )

        # Create audit record
        self.repository.create_audit_record(
            IntegrationAuditRecord(
                tenant_id=ctx.tenant_id,
                audit_id=self._new_id(),
                integration_id=integration_id,
                action=AuditAction.INTEGRATION_UPDATED,
                performed_by=ctx.user_id,
                result="success",
                timestamp=now,
                metadata={"changed_fields": changed_fields},
                ttl=_compute_ttl(),
            )
        )

        return updated

    # ------------------------------------------------------------------
    # Delete
    # ------------------------------------------------------------------

    def delete_integration(self, ctx: Any, integration_id: str) -> None:
        """Soft-delete integration and schedule secret deletion."""
        # Get current integration
        record = self.repository.get_by_id(ctx.tenant_id, integration_id)
        if record is None:
            raise IntegrationNotFoundError(integration_id)

        version = record.get("version", 1)
        if isinstance(version, str):
            version = int(version)

        # Soft-delete DDB record
        self.repository.soft_delete(
            tenant_id=ctx.tenant_id,
            integration_id=integration_id,
            expected_version=version,
        )

        # Schedule secret deletion (30-day recovery window)
        secret_arn = record.get("secret_arn")
        self.secrets_gateway.delete_secret(
            secret_arn=secret_arn,
            recovery_window_days=30,
        )

        # Publish event
        now = datetime.now(UTC)
        self._publish_event(
            IntegrationDeleted(
                tenant_id=ctx.tenant_id,
                integration_id=integration_id,
                integration_name=record.get("name", ""),
                performed_by=ctx.user_id,
                occurred_at=now,
            )
        )

        # Create audit record
        self.repository.create_audit_record(
            IntegrationAuditRecord(
                tenant_id=ctx.tenant_id,
                audit_id=self._new_id(),
                integration_id=integration_id,
                action=AuditAction.INTEGRATION_DELETED,
                performed_by=ctx.user_id,
                result="success",
                timestamp=now,
                ttl=_compute_ttl(),
            )
        )

    # ------------------------------------------------------------------
    # Rotate Credentials
    # ------------------------------------------------------------------

    def rotate_credentials(
        self, ctx: Any, integration_id: str, new_credentials: dict
    ) -> RotationResult:
        """Rotate credentials with concurrency control."""
        # Get current integration
        record = self.repository.get_by_id(ctx.tenant_id, integration_id)
        if record is None:
            raise IntegrationNotFoundError(integration_id)

        # A deleted integration does not exist to a caller (GET answers 404), and its
        # secret is scheduled for deletion, so a rotation could only fail, and
        # restoring a blanket ``active`` on failure would resurrect it as an active
        # integration pointing at a secret pending deletion. ``revoked`` is an
        # explicit security decision; re-keying must not silently undo it.
        original_status = str(record.get("status") or IntegrationStatus.ACTIVE.value)
        if original_status == IntegrationStatus.DELETED.value:
            raise IntegrationNotFoundError(integration_id)
        if original_status == IntegrationStatus.REVOKED.value:
            raise IntegrationNotActiveError(integration_id)

        auth_method = record.get("auth_method")
        secret_arn = record.get("secret_arn")
        current_version = record.get("version", 1)
        if isinstance(current_version, str):
            current_version = int(current_version)
        secret_version = record.get("secret_version", "v1")

        # Validate credentials against auth method
        from .models import AuthMethod as AuthMethodEnum

        am = AuthMethodEnum(auth_method) if isinstance(auth_method, str) else auth_method
        new_credentials = checked_credentials(record.get("provider"), am, new_credentials)
        # Re-keying the client credentials must not sign the user out: the tokens are
        # the sign-in flow's and the refresher's, not the person's. Another client id
        # is another app, whose tokens these are not, so the integration starts over.
        signed_out = False
        if am is AuthMethodEnum.OAUTH2_AUTHORIZATION_CODE:
            current = self.secrets_gateway.get_secret_value(secret_arn=secret_arn)
            if current.get("clientId") == new_credentials.get("clientId"):
                new_credentials = {
                    **new_credentials,
                    **{k: current[k] for k in OAUTH_TOKEN_FIELDS if k in current},
                }
            else:
                signed_out = bool(record.get("oauth_state"))

        # Acquire rotation lock via conditional update
        try:
            self.repository.update(
                tenant_id=ctx.tenant_id,
                integration_id=integration_id,
                updates={"status": IntegrationStatus.ROTATING.value},
                expected_version=current_version,
            )
        except Exception as exc:
            # ConflictError or any other error means lock acquisition failed
            raise RotationInProgressError(integration_id) from exc

        try:
            # Rotate in Secrets Manager (AWSCURRENT / AWSPREVIOUS)
            new_version_id, version_stage = self.secrets_gateway.rotate_secret(
                secret_arn=secret_arn,
                new_credentials=new_credentials,
            )

            # Update integration record — including the schedule's dates, which
            # used to be computed here for the response and then thrown away, so the
            # reminder worker and the console never saw a due date.
            now = datetime.now(UTC)
            schedule = schedule_rotation(
                record.get("rotation_config") or {}, last_rotated_at=now, anchor=now
            )
            next_rotation_at = schedule.next_rotation_at if schedule else None

            update_fields: dict[str, Any] = {
                "status": IntegrationStatus.ACTIVE.value,
                "secret_version": new_version_id,
                "rotation_config": schedule,
            }
            if signed_out:
                update_fields["oauth_state"] = None

            self.repository.update(
                tenant_id=ctx.tenant_id,
                integration_id=integration_id,
                updates=update_fields,
                expected_version=current_version + 1,  # Already incremented by lock
                remove=REFRESH_SCHEDULE_ATTRIBUTES if signed_out else (),
            )

            # Publish event + audit
            self._publish_event(
                CredentialRotated(
                    tenant_id=ctx.tenant_id,
                    integration_id=integration_id,
                    previous_version=str(secret_version),
                    new_version=new_version_id,
                    performed_by=ctx.user_id,
                    occurred_at=now,
                )
            )

            self.repository.create_audit_record(
                IntegrationAuditRecord(
                    tenant_id=ctx.tenant_id,
                    audit_id=self._new_id(),
                    integration_id=integration_id,
                    action=AuditAction.CREDENTIAL_ROTATED,
                    performed_by=ctx.user_id,
                    result="success",
                    timestamp=now,
                    metadata={
                        "previous_version": str(secret_version),
                        "new_version": new_version_id,
                    },
                    ttl=_compute_ttl(),
                )
            )

            # Invalidate credential cache for this integration
            invalidate_credential_cache(ctx.tenant_id, integration_id)

            return RotationResult(
                integration_id=integration_id,
                secret_version=new_version_id,
                rotated_at=now,
                next_rotation_at=next_rotation_at,
                version_stage=version_stage,
            )

        except RotationInProgressError:
            raise
        except Exception:
            # Release the lock by restoring the status it had BEFORE this attempt —
            # never a blanket ``active``, which is how a failed rotation of a deleted
            # integration resurrected it. A status that was already ``rotating`` (a
            # previous attempt that died holding the lock) is released to ``active``,
            # the state a rotation would have left it in.
            released = (
                IntegrationStatus.ACTIVE.value
                if original_status == IntegrationStatus.ROTATING.value
                else original_status
            )
            with contextlib.suppress(Exception):
                self.repository.update(
                    tenant_id=ctx.tenant_id,
                    integration_id=integration_id,
                    updates={"status": released},
                    expected_version=current_version + 1,
                )
            raise

    # ------------------------------------------------------------------
    # Test Connection
    # ------------------------------------------------------------------

    def test_connection(
        self,
        ctx: Any,
        integration_id: str,
        expect: ProbeExpectations = ProbeExpectations.NONE,
    ) -> ConnectionTestResult:
        """Test the integration with its provider's connection probe.

        The secret is read here, then handed to the probe the registry selects for the
        integration's ``(provider, type)``. The probe decides what is contacted: the
        default probe contacts nothing and reports only that the secret is readable; a
        provider probe (``infra/probes/``) may call the integration's own configured
        endpoints. ``expect`` optionally says what the credential must be able to do;
        ``sameEndpointAs`` is resolved here, before the probe runs, so a mismatched pair
        costs no network call. The credential never leaves this call: the result holds
        only check names, a reason code and the probe's typed facts.

        """
        record = self.repository.get_by_id(ctx.tenant_id, integration_id)
        if record is None or record.get("status") == IntegrationStatus.DELETED.value:
            raise IntegrationNotFoundError(integration_id)

        probe = self.probes.for_key(_probe_key(record))
        now = datetime.now(UTC)
        start_time = time.monotonic()
        deadline = start_time + PROBE_BUDGET_SECONDS

        try:
            credentials = self.secrets_gateway.get_secret_value(secret_arn=record.get("secret_arn"))
        except Exception as exc:
            logger.warning(
                "Connection test could not read the credential",
                extra={"integration_id": integration_id, "error_type": type(exc).__name__},
            )
            outcome = ProbeOutcome(
                passed=False,
                reason=ProbeReason.CREDENTIAL_UNREADABLE,
                message=f"Credential could not be read: {type(exc).__name__}",
                checks=(ProbeCheck(name=CheckName.CREDENTIAL_READABLE, status=CheckStatus.FAILED),),
            )
        else:
            outcome = self._same_endpoint_refusal(
                ctx, integration_id, probe, credentials, expect
            ) or self._run_probe(probe, integration_id, credentials, expect, deadline)

        latency_ms = round((time.monotonic() - start_time) * 1000, 2)
        result = ConnectionTestResult(
            status="success" if outcome.passed else "failure",
            latency_ms=latency_ms,
            message=outcome.message,
            tested_at=now,
            probe=probe.name,
            reason=outcome.reason.value,
            checks=[check.model_dump(mode="json") for check in outcome.checks],
            facts=outcome.facts.model_dump(mode="json", exclude_none=True),
        )

        self.repository.create_audit_record(
            IntegrationAuditRecord(
                tenant_id=ctx.tenant_id,
                audit_id=self._new_id(),
                integration_id=integration_id,
                action=AuditAction.CONNECTION_TESTED,
                performed_by=_performed_by(ctx),
                result=result.status,
                timestamp=now,
                metadata={
                    "latency_ms": result.latency_ms,
                    "message": result.message,
                    "probe": result.probe,
                    "reason": result.reason,
                    "purpose": expect.purpose,
                    "same_endpoint_as": expect.same_endpoint_as,
                },
                ttl=_compute_ttl(),
            )
        )
        logger.info(
            "Connection probe finished",
            extra={
                "integration_id": integration_id,
                "probe": result.probe,
                "reason": result.reason,
                "latency_ms": result.latency_ms,
            },
        )
        return result

    def _run_probe(
        self,
        probe: Any,
        integration_id: str,
        credentials: Any,
        expect: ProbeExpectations,
        deadline: float,
    ) -> ProbeOutcome:
        """Run the probe; an exception escaping it is a bug, reported as ``PROBE_ERROR``."""
        try:
            outcome = probe.run(credentials, expect, deadline)
        except Exception:
            logger.exception(
                "Connection probe raised",
                extra={"integration_id": integration_id, "probe": probe.name},
            )
            return ProbeOutcome(
                passed=False,
                reason=ProbeReason.PROBE_ERROR,
                message="The connection test could not be completed",
                checks=(ProbeCheck(name=CheckName.CREDENTIAL_READABLE, status=CheckStatus.PASSED),),
            )
        if expect.same_endpoint_as:
            # The service's own check ran and passed before the probe; report it.
            same = ProbeCheck(name=CheckName.SAME_ENDPOINT, status=CheckStatus.PASSED)
            outcome = replace(outcome, checks=(same, *outcome.checks))
        return outcome

    def _same_endpoint_refusal(
        self,
        ctx: Any,
        integration_id: str,
        probe: Any,
        credentials: Any,
        expect: ProbeExpectations,
    ) -> ProbeOutcome | None:
        """Refuse when ``sameEndpointAs`` names an integration on another host.

        The other integration is read in the same tenant; it must be served by the same
        probe (hosts of different kinds of system are not comparable). Only the yes/no
        leaves this method: the other integration's host is never returned.
        """
        other_id = expect.same_endpoint_as
        if not other_id:
            return None

        def refusal(reason: ProbeReason, message: str) -> ProbeOutcome:
            return ProbeOutcome(
                passed=False,
                reason=reason,
                message=message,
                checks=(ProbeCheck(name=CheckName.SAME_ENDPOINT, status=CheckStatus.FAILED),),
            )

        unresolved = refusal(
            ProbeReason.SAME_ENDPOINT_UNRESOLVED,
            "The integration to compare endpoints with could not be resolved",
        )
        if other_id == integration_id:
            other_credentials = credentials
        else:
            other = self.repository.get_by_id(ctx.tenant_id, other_id)
            if other is None or other.get("status") == IntegrationStatus.DELETED.value:
                return unresolved
            if self.probes.for_key(_probe_key(other)) is not probe:
                return unresolved
            try:
                other_credentials = self.secrets_gateway.get_secret_value(
                    secret_arn=other.get("secret_arn")
                )
            except Exception as exc:
                logger.warning(
                    "Connection test could not read the comparison credential",
                    extra={"integration_id": other_id, "error_type": type(exc).__name__},
                )
                return unresolved

        try:
            mine = probe.endpoint_host(credentials)
            theirs = probe.endpoint_host(other_credentials)
        except Exception:
            mine = theirs = None
        if mine is None or theirs is None or mine != theirs:
            return refusal(
                ProbeReason.ENDPOINT_MISMATCH,
                "The integration's endpoint is not the same host as the one it must match",
            )
        return None

    def _audit_credential_access(
        self,
        *,
        tenant_id: str,
        integration_id: str,
        consumer: str,
    ) -> None:
        """Audit every resolution, including in-memory cache hits."""
        self.repository.create_audit_record(
            IntegrationAuditRecord(
                tenant_id=tenant_id,
                audit_id=self._new_id(),
                integration_id=integration_id,
                action=AuditAction.CREDENTIAL_ACCESSED,
                performed_by=consumer,
                result="success",
                timestamp=datetime.now(UTC),
                ttl=_compute_ttl(),
            )
        )

    # ------------------------------------------------------------------
    # Resolve by Name (Internal API)
    # ------------------------------------------------------------------

    def resolve_by_name(
        self,
        tenant_id: str,
        integration_name: str,
        *,
        consumer: str = "service:unknown",
    ) -> ResolvedCredential:
        """Resolve integration name → secretArn for pipeline service."""
        cache_key = f"{tenant_id}:{integration_name}"

        # Check in-memory cache
        entry = _credential_cache.get(cache_key)
        if entry is not None:
            cached_result, expiry = entry
            if time.time() < expiry:
                self._audit_credential_access(
                    tenant_id=tenant_id,
                    integration_id=cached_result.integration_id,
                    consumer=consumer,
                )
                return cached_result
            # Evict expired entry
            _credential_cache.pop(cache_key, None)

        # Resolve from DynamoDB via GSI2
        record = self.repository.get_by_name(tenant_id, integration_name)
        if record is None:
            raise IntegrationNotFoundError(integration_name)

        status = record.get("status", "")
        if not _resolvable(status):
            integration_id = record.get("integration_id", integration_name)
            raise IntegrationNotActiveError(integration_id)

        # Build result
        from .models import AuthMethod as AuthMethodEnum

        auth_method_val = record.get("auth_method")
        result = ResolvedCredential(
            integration_id=record.get("integration_id", ""),
            secret_arn=record.get("secret_arn", ""),
            auth_method=AuthMethodEnum(auth_method_val)
            if isinstance(auth_method_val, str)
            else auth_method_val,
            status=IntegrationStatus(status) if isinstance(status, str) else status,
            version_stage="AWSCURRENT",
            provider=record.get("provider"),
            type=record.get("type"),
            # Who may bind it and where it may go; enforced by the pipelines deploy step
            # and the node middleware, never by this service.
            node_types=list(record.get("node_types") or []),
            allowed_hosts=list(record.get("allowed_hosts") or []),
        )

        # Cache result
        _credential_cache[cache_key] = (result, time.time() + CACHE_TTL_SECONDS)

        # Audit
        self._audit_credential_access(
            tenant_id=tenant_id,
            integration_id=result.integration_id,
            consumer=consumer,
        )

        return result

    # ------------------------------------------------------------------
    # Get Credentials (Internal API)
    # ------------------------------------------------------------------

    def get_credentials(
        self,
        tenant_id: str,
        integration_id: str,
        consumer: str,
    ) -> ResolvedCredential:
        """Get credential ARN for model/search/agent service."""
        cache_key = f"{tenant_id}:id:{integration_id}"

        # Check in-memory cache
        entry = _credential_cache.get(cache_key)
        if entry is not None:
            cached_result, expiry = entry
            if time.time() < expiry:
                self._audit_credential_access(
                    tenant_id=tenant_id,
                    integration_id=integration_id,
                    consumer=consumer,
                )
                return cached_result
            _credential_cache.pop(cache_key, None)

        # DDB lookup
        record = self.repository.get_by_id(tenant_id, integration_id)
        if record is None:
            raise IntegrationNotFoundError(integration_id)

        status = record.get("status", "")
        if not _resolvable(status):
            raise IntegrationNotActiveError(integration_id)

        # Build result
        from .models import AuthMethod as AuthMethodEnum

        auth_method_val = record.get("auth_method")
        result = ResolvedCredential(
            integration_id=integration_id,
            secret_arn=record.get("secret_arn", ""),
            auth_method=AuthMethodEnum(auth_method_val)
            if isinstance(auth_method_val, str)
            else auth_method_val,
            status=IntegrationStatus(status) if isinstance(status, str) else status,
            version_stage="AWSCURRENT",
            provider=record.get("provider"),
            type=record.get("type"),
            node_types=list(record.get("node_types") or []),
            allowed_hosts=list(record.get("allowed_hosts") or []),
        )

        # Cache result
        _credential_cache[cache_key] = (result, time.time() + CACHE_TTL_SECONDS)

        # Audit
        self._audit_credential_access(
            tenant_id=tenant_id,
            integration_id=integration_id,
            consumer=consumer,
        )

        return result

    # ------------------------------------------------------------------
    # Event Publishing Helper
    # ------------------------------------------------------------------

    def _publish_event(self, event: Any) -> None:
        """Publish a domain event via the injected event_publisher.

        Accepts domain event dataclasses with source and detail_type fields.
        The publisher can be either:
        - A callable (shared_utilities.publish_event) that accepts a dataclass directly
        - An object with a .publish() method (legacy EventPublisher class)
        """
        with contextlib.suppress(Exception):
            if callable(self.event_publisher) and not hasattr(self.event_publisher, "publish"):
                # shared_utilities.publish_event — accepts dataclass directly
                self.event_publisher(event)
            else:
                # Legacy EventPublisher.publish() interface
                self.event_publisher.publish(
                    source=event.source,
                    detail_type=event.detail_type,
                    tenant_id=event.tenant_id,
                    correlation_id=getattr(event, "correlation_id", ""),
                    performed_by=getattr(event, "performed_by", ""),
                    detail={
                        k: v
                        for k, v in event.__dict__.items()
                        if k
                        not in (
                            "source",
                            "detail_type",
                            "tenant_id",
                            "correlation_id",
                            "performed_by",
                        )
                    },
                )
