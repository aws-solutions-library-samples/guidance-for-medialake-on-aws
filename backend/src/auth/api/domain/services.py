"""API-key domain service — orchestration layer (pure Python, no AWS imports).

Owns secret generation, hashing (matching the authorizer's HMAC-SHA256),
validation, and the create/list/get/revoke/rotate use cases. Delegates all
persistence to an injected repository and event publishing to an injected
publisher callable.

Security invariants:
- The plaintext secret is generated here, returned to the caller **once**, and
  never persisted, logged, or put in an event — only its HMAC-SHA256 hash is
  stored. HMAC prevents offline brute-force if the table is ever compromised
  (the attacker also needs the HMAC secret from Secrets Manager).
- Every read/write is keyed by ``tenant_id`` from the request context; a caller
  can never see or mutate a key outside its own tenant.
"""

from __future__ import annotations

import hashlib
import hmac as hmac_mod
import os
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from domain.events import ApiKeyCreated, ApiKeyRevoked, ApiKeyRotated
from domain.models import ApiKey, ApiKeyStatus

from shared_utilities import new_id
from shared_utilities.exceptions import ForbiddenError, NotFoundError, ValidationError
from shared_utilities.permissions import permission_granted

# --- Validation / policy bounds ---
NAME_MIN_LEN = 3
NAME_MAX_LEN = 100
MAX_EXPIRY_DAYS = 365
# Rotation grace-period default + bounds.
DEFAULT_GRACE_HOURS = 24
MIN_GRACE_HOURS = 0
MAX_GRACE_HOURS = 168  # 7 days

#: Bounds on a key's ``requestsPerMinute``. The ceiling is a deliberately generous
#: issuance-policy bound: the authorizer shards high-volume windows into exact
#: per-partition quotas, so this value remains technically enforceable without one
#: hot counter key. The floor is 1 rather than 0 because the limiter treats a
#: non-positive limit as unlimited, so ``0`` would read as "no requests" while
#: meaning the opposite.
MIN_REQUESTS_PER_MINUTE = 1
MAX_REQUESTS_PER_MINUTE = 60_000

# Secret entropy (URL-safe token bytes → ~43 chars after the prefix).
_SECRET_NBYTES = 32

#: Environment variable carrying the ARN of the auto-generated HMAC secret.
#: The ARN travels in the environment; the VALUE is fetched from Secrets Manager
#: at call time and cached by ``get_secret``. The plaintext key is deliberately
#: never placed in a Lambda environment variable.
HMAC_SECRET_ARN_ENV = "API_KEY_HMAC_SECRET_ARN"


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def _hmac_key() -> bytes:
    """Fetch the HMAC key from Secrets Manager (cached by ``get_secret``).

    Raises:
        RuntimeError: If the secret ARN is not configured.
    """
    arn = os.environ.get(HMAC_SECRET_ARN_ENV, "")
    if not arn:
        raise RuntimeError(f"{HMAC_SECRET_ARN_ENV} must be configured to issue API keys")
    from shared_utilities.config_utils import get_secret

    # parse_json=False: the secret is raw key material, not a JSON document.
    return str(get_secret(arn, parse_json=False)).encode()


def hash_secret(plaintext: str) -> str:
    """HMAC-SHA256 hex of the plaintext — the ONLY representation ever persisted.

    Must match the authorizer's ``APIKeyStrategy._hash_key`` exactly: both key off
    the same auto-generated secret. HMAC rather than a bare digest because the key
    format is publicly known (``ml_live_``/``ml_test_`` prefix), so a bare digest
    would be precomputable if the api-keys table leaked. It stays deterministic,
    which the authorizer's hash-indexed GSI lookup requires.

    Raises:
        RuntimeError: If the HMAC secret is not configured.
    """
    return hmac_mod.new(_hmac_key(), plaintext.encode(), hashlib.sha256).hexdigest()


def generate_secret(is_prod: bool) -> str:
    """Generate a high-entropy plaintext secret with an environment prefix."""
    prefix = "ml_live_" if is_prod else "ml_test_"
    return f"{prefix}{secrets.token_urlsafe(_SECRET_NBYTES)}"


class ApiKeyService:
    """Orchestrates API-key lifecycle operations."""

    def __init__(
        self,
        repository: Any,
        *,
        publish: Callable[[Any], Any],
        is_prod: bool = False,
        actor_permissions: list[str] | None = None,
    ) -> None:
        self.repository = repository
        self._publish = publish
        self._is_prod = is_prod
        # Omission is fail-closed for issuance and rotation. Read/revoke callers
        # do not need actor permissions and continue to use the same service.
        self._actor_permissions = tuple(actor_permissions or [])

    # ------------------------------------------------------------------
    # Create
    # ------------------------------------------------------------------

    def create_key(
        self,
        *,
        tenant_id: str,
        name: str,
        expires_at: str,
        allowed_actions: list[str],
        user_id: str,
        allowed_resources: list[str] | None = None,
        allowed_ips: list[str] | None = None,
        rate_limit: dict[str, int] | None = None,
    ) -> tuple[ApiKey, str]:
        """Create a key. Returns ``(record, plaintext_secret)``.

        The plaintext is returned to the caller here and NOWHERE else — the
        stored record carries only the hash.
        """
        self._validate_name(name)
        self._validate_expiry(expires_at)
        self._validate_actions(allowed_actions)
        self._enforce_delegation_ceiling(allowed_actions)
        self._validate_rate_limit(rate_limit)

        plaintext = generate_secret(self._is_prod)
        key_hash = hash_secret(plaintext)
        now = _iso(_now())

        record = ApiKey(
            key_id=new_id(),
            tenant_id=tenant_id,
            name=name,
            key_hash=key_hash,
            key_prefix=plaintext[:12],
            status=ApiKeyStatus.ACTIVE,
            expires_at=expires_at,
            allowed_actions=allowed_actions,
            allowed_resources=allowed_resources or [],
            allowed_ips=allowed_ips or [],
            rate_limit=rate_limit or {"requestsPerMinute": 100},
            created_by=user_id,
            created_at=now,
        )
        self.repository.create(record)
        self._publish(
            ApiKeyCreated(
                tenant_id=tenant_id,
                key_id=record.key_id,
                name=record.name,
                key_prefix=record.key_prefix,
            )
        )
        return record, plaintext

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    def list_keys(
        self,
        tenant_id: str,
        *,
        cursor: str | None = None,
        page_size: int = 20,
    ) -> tuple[list[ApiKey], str | None]:
        """List a tenant's keys (metadata only)."""
        return self.repository.list_by_tenant(tenant_id, cursor=cursor, page_size=page_size)

    def get_key(self, tenant_id: str, key_id: str) -> ApiKey:
        """Get one key or raise NotFoundError (tenant-scoped)."""
        record = self.repository.get(tenant_id, key_id)
        if record is None:
            raise NotFoundError(f"API key '{key_id}' not found")
        return record

    # ------------------------------------------------------------------
    # Revoke
    # ------------------------------------------------------------------

    def revoke_key(self, tenant_id: str, key_id: str) -> None:
        """Revoke a key (permanent — a revoked key can never be reactivated)."""
        record = self.get_key(tenant_id, key_id)
        self.repository.set_status(tenant_id, key_id, ApiKeyStatus.REVOKED)
        self._publish(ApiKeyRevoked(tenant_id=tenant_id, key_id=key_id, name=record.name))

    # ------------------------------------------------------------------
    # Rotate
    # ------------------------------------------------------------------

    def rotate_key(
        self,
        tenant_id: str,
        key_id: str,
        *,
        user_id: str,
        grace_hours: int = DEFAULT_GRACE_HOURS,
    ) -> tuple[ApiKey, str]:
        """Rotate a key: issue a new secret inheriting the old key's scope.

        Both keys stay valid during the grace window; the old key is stamped
        with ``grace_expires_at`` and auto-revokes when the window elapses.
        Returns ``(new_record, new_plaintext)``.
        """
        self._validate_grace(grace_hours)
        old = self.get_key(tenant_id, key_id)
        if old.status != ApiKeyStatus.ACTIVE:
            raise ValidationError(f"Cannot rotate a key with status '{old.status}'", field="status")
        self._enforce_delegation_ceiling(old.allowed_actions)

        plaintext = generate_secret(self._is_prod)
        key_hash = hash_secret(plaintext)
        now = _now()
        grace_expires = _iso(now + timedelta(hours=grace_hours))

        new_record = ApiKey(
            key_id=new_id(),
            tenant_id=tenant_id,
            name=old.name,
            key_hash=key_hash,
            key_prefix=plaintext[:12],
            status=ApiKeyStatus.ACTIVE,
            expires_at=old.expires_at,
            allowed_actions=old.allowed_actions,
            allowed_resources=old.allowed_resources,
            allowed_ips=old.allowed_ips,
            rate_limit=old.rate_limit,
            created_by=user_id,
            created_at=_iso(now),
        )
        # Persist the new key, then mark the old one as rotated (grace window).
        self.repository.create(new_record)
        self.repository.mark_rotated(
            tenant_id,
            key_id,
            rotated_to=new_record.key_id,
            grace_expires_at=grace_expires,
        )
        self._publish(
            ApiKeyRotated(
                tenant_id=tenant_id,
                key_id=new_record.key_id,
                rotated_from=key_id,
                name=old.name,
            )
        )
        return new_record, plaintext

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_name(name: str) -> None:
        if not (NAME_MIN_LEN <= len(name) <= NAME_MAX_LEN):
            raise ValidationError(
                f"Name must be {NAME_MIN_LEN}-{NAME_MAX_LEN} characters", field="name"
            )

    @staticmethod
    def _validate_expiry(expires_at: str) -> None:
        if not expires_at:
            raise ValidationError("expiresAt is required", field="expiresAt")
        try:
            expiry = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValidationError(
                "expiresAt must be an ISO-8601 timestamp", field="expiresAt"
            ) from exc
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=UTC)
        now = _now()
        if expiry <= now:
            raise ValidationError("expiresAt must be in the future", field="expiresAt")
        if expiry > now + timedelta(days=MAX_EXPIRY_DAYS):
            raise ValidationError(
                f"expiresAt must be within {MAX_EXPIRY_DAYS} days", field="expiresAt"
            )

    @staticmethod
    def _validate_actions(allowed_actions: list[str]) -> None:
        if not allowed_actions:
            raise ValidationError("allowedActions must not be empty", field="allowedActions")
        for action in allowed_actions:
            if ":" not in action:
                raise ValidationError(
                    f"Invalid capability '{action}' — expected 'resource:action'",
                    field="allowedActions",
                )

    def _enforce_delegation_ceiling(self, allowed_actions: list[str]) -> None:
        """Deny issuing a credential with authority the actor does not hold.

        The shared matcher preserves resource/action wildcard semantics and the
        platform carve-out, so a tenant ``*:*`` cannot delegate platform scopes.
        Missing actor context intentionally grants nothing.
        """
        for action in allowed_actions:
            if not permission_granted(self._actor_permissions, action):
                raise ForbiddenError(
                    f"Cannot delegate capability '{action}' that the caller does not hold"
                )

    @staticmethod
    def _validate_grace(grace_hours: int) -> None:
        if not (MIN_GRACE_HOURS <= grace_hours <= MAX_GRACE_HOURS):
            raise ValidationError(
                f"graceHours must be {MIN_GRACE_HOURS}-{MAX_GRACE_HOURS}", field="graceHours"
            )

    @staticmethod
    def _validate_rate_limit(rate_limit: dict[str, int] | None) -> None:
        """Bound the caller-supplied rate limit.

        This was stored unvalidated, so an issued key could name any ceiling it
        liked — including one far above what the authorizer's counter can enforce,
        which made the field read as a control while granting none. A non-positive
        value was worse than useless: the limiter treats it as unlimited (denying all
        traffic on a bad config value would be its own outage), so ``0`` silently
        meant "no limit" rather than "no requests".
        """
        if rate_limit is None:
            return

        rpm = rate_limit.get("requestsPerMinute")
        if rpm is None:
            raise ValidationError("rateLimit must specify requestsPerMinute", field="rateLimit")
        if not isinstance(rpm, int) or isinstance(rpm, bool):
            raise ValidationError(
                "rateLimit.requestsPerMinute must be an integer", field="rateLimit"
            )
        if not (MIN_REQUESTS_PER_MINUTE <= rpm <= MAX_REQUESTS_PER_MINUTE):
            raise ValidationError(
                f"rateLimit.requestsPerMinute must be "
                f"{MIN_REQUESTS_PER_MINUTE}-{MAX_REQUESTS_PER_MINUTE}",
                field="rateLimit",
            )
