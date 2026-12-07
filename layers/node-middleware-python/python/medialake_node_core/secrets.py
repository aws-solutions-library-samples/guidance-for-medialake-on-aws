"""Secret placeholder resolution for node configuration.

Node authors declare secrets by writing ``{{secrets.NAME}}`` placeholders
into their node config.  The middleware calls :func:`resolve_secrets` at
invocation time to produce an in-memory copy of the config with every
placeholder substituted for the actual secret value fetched from AWS
Secrets Manager.

Contract:

* The input dict is **not mutated**.  A new dict (with recursively
  copied children) is returned.
* Each distinct secret name is fetched at most once per call via
  memoisation, so a config that references the same secret in ten
  places pays for a single ``GetSecretValue`` round-trip.
* Resolved values are additionally cached for 15 minutes at MODULE level, so a
  warm container does not re-fetch on every invocation. The accepted trade is
  that a rotated or revoked secret stays usable from a warm container for up to
  that window; set ``NODE_SECRET_CACHE_TTL_SECONDS=0`` to opt out per node.
  Failed lookups are never cached.
* Non-string scalars (ints, booleans, ``None``) pass through
  unchanged.  Lists are recursed into.  Anything that is not a
  string, dict, or list is returned as-is.
* Missing or inaccessible secrets surface as
  :class:`SecretResolutionError` with the secret name included for
  log-friendly debugging.
* Secret *values* are never logged — only the referenced secret
  *names*.

Behaviour:

* Secrets are resolved in-memory only.
* Missing secrets surface as a structured error the decorator
  can forward to SFN ``Catch``.
"""

from __future__ import annotations

import os
import re
import time
from typing import Any

__all__ = [
    "SecretResolutionError",
    "clear_secret_cache",
    "redact_secret_values",
    "resolve_secrets",
    "secret_reference",
]

#: Placeholder syntax: ``{{secrets.NAME}}`` with optional whitespace.  The
#: name may contain alphanumerics, hyphens, underscores, dots, colons,
#: and forward slashes to support Secrets Manager ARN-style names.
_SECRET_PLACEHOLDER_RE = re.compile(r"\{\{\s*secrets\.([A-Za-z0-9_/\-:.]+)\s*\}\}")

#: Default cache window for a resolved secret, in seconds.
#:
#: 15 minutes, matching the platform-wide credential cache window. The
#: memoisation inside :func:`resolve_secrets` is per-CALL, so without this a node
#: that runs once per object paid one ``GetSecretValue`` per invocation — latency
#: on every step, and a throttling risk on a fan-out of thousands.
#:
#: The trade is explicit and accepted: a rotated or revoked secret stays usable
#: from a WARM container for up to this long. The Integration Service busts its
#: own cache on rotation, but a node Lambda has no way to observe that, so the
#: TTL is the bound. Set ``NODE_SECRET_CACHE_TTL_SECONDS=0`` to disable caching
#: for a node that must never serve a stale credential.
_DEFAULT_CACHE_TTL_SECONDS = 15 * 60

#: Module-level (warm-container) cache: ``{secret_name: (value, expires_at)}``.
#: Deliberately module-level so it survives across invocations of the same
#: container; it is process-local, so it never crosses tenants any more than the
#: container itself does.
_SECRET_CACHE: dict[str, tuple[str, float]] = {}


def _cache_ttl_seconds() -> float:
    """Resolve the cache window, allowing a per-node override."""
    raw = os.environ.get("NODE_SECRET_CACHE_TTL_SECONDS")
    if raw is None or raw == "":
        return float(_DEFAULT_CACHE_TTL_SECONDS)
    try:
        ttl = float(raw)
    except ValueError:
        return float(_DEFAULT_CACHE_TTL_SECONDS)
    return max(ttl, 0.0)


def clear_secret_cache() -> None:
    """Drop every cached secret value.

    For tests, and for a handler that has just been told a credential changed.
    """
    _SECRET_CACHE.clear()


def _cache_get(name: str) -> str | None:
    """Return a cached value for ``name`` if present and unexpired."""
    entry = _SECRET_CACHE.get(name)
    if entry is None:
        return None
    value, expires_at = entry
    if time.monotonic() >= expires_at:
        _SECRET_CACHE.pop(name, None)
        return None
    return value


def _cache_put(name: str, value: str) -> None:
    """Cache ``value`` for ``name`` unless caching is disabled."""
    ttl = _cache_ttl_seconds()
    if ttl <= 0:
        return
    _SECRET_CACHE[name] = (value, time.monotonic() + ttl)


class SecretResolutionError(RuntimeError):
    """Raised when a ``{{secrets.X}}`` placeholder cannot be resolved.

    Attributes:
        secret_name: The secret name that failed to resolve.
    """

    def __init__(self, secret_name: str, reason: str) -> None:
        self.secret_name = secret_name
        super().__init__(f"Failed to resolve secret {secret_name!r}: {reason}")


def secret_reference(name: str) -> str:
    """Return the durable *reference* form of a secret, never its value.

    This is what may be persisted or displayed: it identifies WHICH secret a
    step used without disclosing the value.
    """
    return f"secret://{name}"


def redact_secret_values(value: Any, redactions: dict[str, str]) -> Any:
    """Return a copy of ``value`` with resolved secret values replaced by refs.

    ``redactions`` maps each resolved secret *value* to its
    :func:`secret_reference` form (populate it via ``resolve_secrets(...,
    record_redactions=...)``). Used before persisting or returning a resolved
    config so plaintext never leaves memory — an exact-match string becomes the
    reference outright, and an interpolated string has each occurrence replaced.

    Longest values are replaced first so a short secret that happens to be a
    substring of a longer one cannot mask it partially.
    """
    if not redactions:
        return value
    if isinstance(value, str):
        if value in redactions:
            return redactions[value]
        redacted = value
        for secret_value in sorted(redactions, key=len, reverse=True):
            if secret_value and secret_value in redacted:
                redacted = redacted.replace(secret_value, redactions[secret_value])
        return redacted
    if isinstance(value, dict):
        return {k: redact_secret_values(v, redactions) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_secret_values(item, redactions) for item in value]
    return value


def resolve_secrets(
    config: dict[str, Any],
    *,
    secrets_client: Any = None,
    record_redactions: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Recursively substitute ``{{secrets.NAME}}`` placeholders in ``config``.

    Args:
        config: The node configuration dict.  Not mutated.
        secrets_client: Optional injected Secrets Manager client for
            tests.  When ``None``, a lazy ``boto3`` client is created
            on first use.
        record_redactions: Optional dict the resolver fills with
            ``{secret_value: "secret://NAME"}`` for every secret it fetched.
            Pass it to :func:`redact_secret_values` to turn a resolved config
            back into reference form before persisting or displaying it.

    Returns:
        A new dict with every placeholder replaced by the secret value.

    Raises:
        SecretResolutionError: If a referenced secret cannot be fetched.
    """
    cache: dict[str, str] = {}

    def _client() -> Any:
        nonlocal secrets_client
        if secrets_client is None:
            import boto3

            secrets_client = boto3.client("secretsmanager")
        return secrets_client

    def _fetch(name: str) -> str:
        if name in cache:
            return cache[name]

        # Warm-container cache. Recorded into the per-call cache and into
        # ``record_redactions`` exactly as a fresh fetch would be — a cached value
        # that skipped redaction recording would leak plaintext into a persisted
        # config, which is the opposite of what this module exists for.
        cached = _cache_get(name)
        if cached is not None:
            cache[name] = cached
            if record_redactions is not None and cached:
                record_redactions[cached] = secret_reference(name)
            return cached

        try:
            resp = _client().get_secret_value(SecretId=name)
        except Exception as exc:
            # Failures are NOT cached: a transient throttle or a permission fix
            # must not be remembered for the whole TTL.
            raise SecretResolutionError(name, str(exc)) from exc
        value = resp.get("SecretString")
        if value is None:
            # Binary secrets are not supported for config interpolation.
            raise SecretResolutionError(
                name,
                "secret has no SecretString (binary secrets are not supported)",
            )
        cache[name] = value
        _cache_put(name, value)
        if record_redactions is not None and value:
            record_redactions[value] = secret_reference(name)
        return value

    def _resolve_string(value: str) -> Any:
        matches = list(_SECRET_PLACEHOLDER_RE.finditer(value))
        if not matches:
            return value
        # When the entire string is a single placeholder, return the
        # raw secret value so callers can get non-string types via
        # their own JSON decoding.
        if len(matches) == 1 and matches[0].span() == (0, len(value)):
            return _fetch(matches[0].group(1))
        return _SECRET_PLACEHOLDER_RE.sub(lambda m: _fetch(m.group(1)), value)

    def _walk(node: Any) -> Any:
        if isinstance(node, str):
            return _resolve_string(node)
        if isinstance(node, dict):
            return {k: _walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [_walk(item) for item in node]
        return node

    result = _walk(config)
    # Top-level must be a dict by contract.
    if not isinstance(result, dict):  # pragma: no cover - defensive
        msg = "resolve_secrets expects a dict at the top level"
        raise TypeError(msg)
    return result
