"""API Key authentication strategy."""

import hashlib
import hmac
import ipaddress
import os
import re
import time
from datetime import datetime

import boto3
from aws_lambda_powertools import Logger
from boto3.dynamodb.conditions import Key

from models import (
    APIKeyRecord,
    AuthStrategy,
    InvalidAPIKeyError,
    Principal,
    PrincipalType,
)
from strategies.base import BaseAuthStrategy
from tenant_setting_gates import tenant_setting_enabled
from tenant_settings import API_KEYS_SETTING

logger = Logger(child=True)

#: Environment variable carrying the ARN of the auto-generated HMAC secret.
#: The ARN travels in the environment; the VALUE is fetched from Secrets Manager
#: and cached per container. The plaintext key is deliberately never placed in a
#: Lambda environment variable.
HMAC_SECRET_ARN_ENV = "API_KEY_HMAC_SECRET_ARN"

#: Cache TTL for the fetched HMAC key. This is on the hot path of every
#: ``Authorization: ApiKey`` request, so it is fetched once per container per
#: window rather than per request. A self-contained cache rather than
#: ``shared_utilities.config_utils.get_secret`` because the authorizer is bundled
#: via ``Code.from_asset()`` and cannot load the shared-utilities layer.
_HMAC_CACHE_TTL_SECONDS = 300

#: (key_bytes, expires_at) — module scope so it survives across invocations.
_hmac_key_cache: tuple[bytes, float] | None = None


def _get_hmac_key() -> bytes:
    """Return the HMAC key, fetching from Secrets Manager at most once per TTL.

    Raises:
        InvalidAPIKeyError: If the ARN is unset or the fetch fails — a deny,
            matching this strategy's fail-closed posture everywhere else. An
            infrastructure fault must never degrade to an unkeyed hash.
    """
    global _hmac_key_cache

    now = time.time()
    if _hmac_key_cache is not None and now < _hmac_key_cache[1]:
        return _hmac_key_cache[0]

    arn = os.environ.get(HMAC_SECRET_ARN_ENV, "")
    if not arn:
        logger.error("%s not configured — failing closed", HMAC_SECRET_ARN_ENV)
        raise InvalidAPIKeyError("API key authentication is not configured")

    try:
        client = boto3.client("secretsmanager")
        secret_string = client.get_secret_value(SecretId=arn)["SecretString"]
    except Exception as e:
        logger.error(
            "Failed to fetch API-key HMAC secret — failing closed", extra={"error": str(e)}
        )
        raise InvalidAPIKeyError("Unable to validate API key") from e

    key = secret_string.encode()
    _hmac_key_cache = (key, now + _HMAC_CACHE_TTL_SECONDS)
    return key


# Hash-index (``HashIndex`` GSI) convention — MUST match what the management API
# writes at issuance. An inbound API-key request carries no tenant context until
# the key is resolved, so the hash index is tenant-independent (the item's
# ``tenant_id`` is read from the resolved record); all downstream data access is
# then tenant-partitioned.
HASH_INDEX_NAME = "HashIndex"
HASH_INDEX_SK = "APIKEY"


def hash_index_pk(key_hash: str) -> str:
    """Build the ``HashIndex`` partition key for a key hash (``HASH#{keyHash}``)."""
    return f"HASH#{key_hash}"


def api_key_resource_allowed(resource_path: str, allowed_resources: list[str]) -> bool:
    """Return whether an API key may access an API resource path.

    Resource scopes use the persisted contract shown in the API-key design:
    normalized API paths such as ``assets/asset-123`` and globs such as
    ``assets/*``. ``*`` is the only metacharacter; every other character is
    matched literally. Empty ``allowedResources`` preserves the established
    meaning "no additional resource narrowing" — ``allowedActions`` still gates
    the route. Once any resource scope is supplied it is authoritative and a
    non-match denies.
    """
    if not allowed_resources:
        return True

    path = resource_path.strip("/")
    if not path:
        return False

    for raw_pattern in allowed_resources:
        if not isinstance(raw_pattern, str):
            continue
        pattern = raw_pattern.strip("/")
        if not pattern:
            continue
        expression = re.escape(pattern).replace(r"\*", ".*")
        if re.fullmatch(expression, path):
            return True
    return False


class APIKeyStrategy(BaseAuthStrategy):
    """API Key authentication strategy."""

    def __init__(self):
        """Initialize API Key strategy."""
        super().__init__(AuthStrategy.API_KEY)
        self.dynamodb = boto3.resource("dynamodb")
        self.api_keys_table_name = os.environ.get("API_KEYS_TABLE_NAME", "")

        if not self.api_keys_table_name:
            logger.warning("API_KEYS_TABLE_NAME not set in environment variables")

    #: Scheme for carrying an API key in the ``Authorization`` header. API keys
    #: deliberately use the same required Gateway identity source as JWT and IAM,
    #: with a disjoint scheme. ``x-api-key`` is not accepted: combining a dummy
    #: Authorization value with a second credential header creates ambiguous
    #: credential precedence and previously enabled authorizer-cache aliasing.
    AUTHORIZATION_SCHEME = "apikey"

    def _extract_api_key(self, headers: dict[str, str]) -> str | None:
        """Extract ``Authorization: ApiKey <key>`` from request headers."""
        auth_header = self._get_header(headers, "Authorization")
        if not auth_header:
            return None

        parts = auth_header.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == self.AUTHORIZATION_SCHEME:
            return parts[1].strip()
        return None

    def can_handle(self, headers: dict[str, str]) -> bool:
        """Whether the request carries the disjoint ``ApiKey`` auth scheme."""
        return self._extract_api_key(headers) is not None

    async def authenticate(self, headers: dict[str, str], **kwargs: dict) -> Principal:
        """Authenticate using API key.

        Args:
            headers: Request headers
            **kwargs: Additional context (source_ip)

        Returns:
            Principal with API key identity

        Raises:
            InvalidAPIKeyError: If API key is invalid, expired, or from disallowed IP
        """
        logger.info("Authenticating with API Key strategy")

        # Extract the sole accepted API-key credential.
        api_key = self._extract_api_key(headers)
        if not api_key:
            raise InvalidAPIKeyError("No API key found in 'Authorization: ApiKey <key>'")

        # Validate API key format (ml_live_xxx or ml_test_xxx)
        if not api_key.startswith(("ml_live_", "ml_test_")):
            raise InvalidAPIKeyError("Invalid API key format")

        # Hash the key for lookup
        key_hash = self._hash_key(api_key)

        # Extract key prefix for efficient lookup
        key_prefix = api_key[:12]  # ml_live_abc

        # Look up API key record
        api_key_record = self._get_api_key_record(key_prefix, key_hash)

        # Validate key status
        if api_key_record.status != "active":
            raise InvalidAPIKeyError(f"API key is {api_key_record.status}")

        # Validate expiration
        if self._is_expired(api_key_record.expires_at):
            raise InvalidAPIKeyError("API key has expired")

        # A rotated (old) key is only valid until its grace window elapses.
        # Enforcing this on the read path is what makes rotation "auto-revoke
        # the old key after grace" (AC #3) actually reject the old secret —
        # the stored ``status`` may still read ``active`` until a background
        # sweep flips it, but the key is denied here the instant grace passes.
        if self._is_grace_expired(api_key_record.grace_expires_at):
            raise InvalidAPIKeyError("API key rotation grace period has elapsed")

        # The tenant setting ``api_keys_enabled``: when a tenant turns API keys off, its
        # existing keys stop working too. Read for the tenant ON THE KEY RECORD (never a value
        # from the request), after the key has proven valid, so a flood of bad keys never reads
        # the tenants table. Fail closed: an unreadable setting refuses (the answer is cached
        # for 60 seconds, 5 on a failure; see ``tenant_settings.py``).
        if not tenant_setting_enabled(API_KEYS_SETTING, api_key_record.tenant_id):
            logger.warning(
                "API keys are turned off for the tenant (or the setting is unreadable)",
                extra={"key_id": api_key_record.key_id, "tenant_id": api_key_record.tenant_id},
            )
            raise InvalidAPIKeyError("API keys are turned off for this tenant")

        # Validate source IP if an allowlist is configured. Missing source identity
        # must deny: treating it as "nothing to check" turns an observability or
        # event-shape failure into an allowlist bypass.
        source_ip = kwargs.get("source_ip")
        if api_key_record.allowed_ips:
            if not source_ip:
                raise InvalidAPIKeyError("Source IP unavailable for IP-restricted API key")
            if not self._is_ip_allowed(source_ip, api_key_record.allowed_ips):
                raise InvalidAPIKeyError(f"IP address {source_ip} not in allowlist")

        # Validate rate limit (configurable per key)
        rate_limit = api_key_record.rate_limit or {"requestsPerMinute": 100}
        self._validate_rate_limit(api_key_record.key_id, rate_limit)

        # NOTE: usage-stat tracking (lastUsedAt / usageCount) is intentionally NOT
        # done here. The authorizer holds a read-only grant on the api-keys table
        # (least privilege); the previous best-effort write targeted a non-existent
        # key schema and silently failed. Usage analytics are deferred and would be
        # owned out-of-band by the management API, not this hot read path
        # (an open question).

        logger.info(
            "API Key authentication successful",
            extra={
                "key_id": api_key_record.key_id,
                "tenant_id": api_key_record.tenant_id,
                "allowed_actions": api_key_record.allowed_actions,
            },
        )

        return Principal(
            principal_type=PrincipalType.API_KEY,
            principal_id=api_key_record.key_id,
            tenant_id=api_key_record.tenant_id,
            permissions=api_key_record.allowed_actions,
            auth_strategy=AuthStrategy.API_KEY,
            metadata={
                "key_name": api_key_record.name,
                "allowed_resources": api_key_record.allowed_resources,
                "rate_limit": rate_limit,
                "created_by": api_key_record.created_by,
            },
        )

    def _hash_key(self, api_key: str) -> str:
        """Hash a presented API key using HMAC-SHA256 with the platform's key.

        HMAC rather than a bare digest because the key format is publicly known
        (``ml_live_``/``ml_test_`` prefix), so a bare digest would be precomputable
        if the api-keys table leaked. It stays deterministic, which the
        ``HashIndex`` GSI lookup below requires.

        Args:
            api_key: Plain text API key

        Returns:
            HMAC-SHA256 hex string

        Raises:
            InvalidAPIKeyError: If the key cannot be resolved — a deny.
        """
        return hmac.new(_get_hmac_key(), api_key.encode(), hashlib.sha256).hexdigest()

    def _get_api_key_record(self, key_prefix: str, key_hash: str) -> APIKeyRecord:
        """Resolve an API key record via the ``HashIndex`` GSI — fail-closed.

        Uses ``table.query(IndexName="HashIndex", ...)`` on ``GSI1PK =
        HASH#{keyHash}`` so lookup is O(1) with **no table scan**. The
        previous implementation scanned with ``Limit=1``, which limits items
        *examined before* the filter — a valid key could return zero items at
        scale and fail intermittently. It also cost O(n) per authentication.

        Fail-closed posture (mirrors the earlier infra-fault vs.
        legitimate-absence distinction; see ``iam_strategy._get_service_identity``):

        - **Missing table config** in a deployed env → raise (infra fault, deny).
        - **DynamoDB error** → raise, log ``error`` (infra fault, deny) — never
          swallowed into a generic "invalid key" that would mask an outage.
        - **Zero items** (indexed lookup succeeded, no such key) → raise
          ``InvalidAPIKeyError``, log ``warning`` (legitimate deny).

        No branch ever returns a permissive default — API keys never get ``["*"]``.

        Args:
            key_prefix: API key prefix (e.g., "ml_live_abc"), for logging only.
            key_hash: SHA-256 hash of the full presented key.

        Returns:
            APIKeyRecord from the database.

        Raises:
            InvalidAPIKeyError: On a missing/unparseable table config, a
                DynamoDB fault, or a genuinely-absent key — always a deny.
        """
        if not self.api_keys_table_name:
            # Missing table config in a deployed env is an infrastructure fault.
            logger.error("API_KEYS_TABLE_NAME not configured — failing closed")
            raise InvalidAPIKeyError("API Keys table not configured")

        try:
            table = self.dynamodb.Table(self.api_keys_table_name)
            response = table.query(
                IndexName=HASH_INDEX_NAME,
                KeyConditionExpression=Key("GSI1PK").eq(hash_index_pk(key_hash)),
                Limit=1,
            )
        except Exception as e:
            # Infrastructure fault — fail closed, do NOT default to permissive.
            logger.error("Failed to fetch API key record — failing closed", extra={"error": str(e)})
            raise InvalidAPIKeyError("Unable to validate API key") from e

        items = response.get("Items")
        if not items:
            # Legitimate absence: indexed lookup succeeded, no such key.
            logger.warning("API key not found", extra={"key_prefix": key_prefix})
            raise InvalidAPIKeyError("Invalid API key")

        return APIKeyRecord(**items[0])

    def _is_expired(self, expires_at: str) -> bool:
        """Check if API key has expired — fail-closed on a parse error.

        An absent or unparseable ``expiresAt`` is treated as **expired**
        (returns ``True`` → deny), not "valid forever". Fixes the previous
        fail-open behaviour where a parse exception returned ``False``.

        Args:
            expires_at: ISO 8601 timestamp.

        Returns:
            True if expired or if the expiry cannot be parsed (fail-closed).
        """
        if not expires_at:
            logger.warning("API key has no expiration — treating as expired (fail-closed)")
            return True
        try:
            expiration = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        except Exception as e:
            logger.warning(
                "Failed to parse expiration date — treating as expired (fail-closed)",
                extra={"error": str(e)},
            )
            return True
        return datetime.now(expiration.tzinfo) > expiration

    def _is_grace_expired(self, grace_expires_at: str | None) -> bool:
        """Whether a rotated key's grace window has elapsed — fail-closed on parse error.

        ``grace_expires_at`` is ``None``/empty for a key that was never rotated
        (still valid — return ``False``). Once set, an unparseable value denies
        (fail-closed), mirroring ``_is_expired``.

        Args:
            grace_expires_at: ISO 8601 timestamp, or ``None`` if never rotated.

        Returns:
            True if the grace window has elapsed or cannot be parsed; False if
            the key was never rotated.
        """
        if not grace_expires_at:
            return False
        try:
            grace_end = datetime.fromisoformat(grace_expires_at.replace("Z", "+00:00"))
        except Exception as e:
            logger.warning(
                "Failed to parse grace expiry — treating as elapsed (fail-closed)",
                extra={"error": str(e)},
            )
            return True
        return datetime.now(grace_end.tzinfo) > grace_end

    def _is_ip_allowed(self, source_ip: str, allowed_ips: list[str]) -> bool:
        """Check if source IP is in allowlist.

        Args:
            source_ip: Source IP address
            allowed_ips: List of allowed IP addresses or CIDR ranges

        Returns:
            True if IP is allowed
        """
        try:
            source = ipaddress.ip_address(source_ip)

            for allowed in allowed_ips:
                # Check if it's a CIDR range
                if "/" in allowed:
                    network = ipaddress.ip_network(allowed, strict=False)
                    if source in network:
                        return True
                else:
                    # Exact IP match
                    if source == ipaddress.ip_address(allowed):
                        return True

            return False

        except Exception as e:
            logger.warning(
                "Failed to validate IP allowlist",
                extra={"source_ip": source_ip, "error": str(e)},
            )
            return False
