"""Configuration and secrets utilities for Media Lake Lambda functions.

Provides cached access to Secrets Manager, SSM Parameter Store, and
environment variables with type coercion.

Usage:
    from shared_utilities.config_utils import get_secret, get_env, get_env_bool

    db_password = get_secret("medialake/db-credentials")
    api_url = get_env("API_BASE_URL", required=True)
    debug = get_env_bool("DEBUG_MODE", default=False)
"""

import json
import os
import time
from typing import Any

import boto3

# In-memory caches with TTL
_secret_cache: dict[str, tuple[Any, float]] = {}
_ssm_cache: dict[str, tuple[str, float]] = {}

# Module-level clients (lazy)
_secrets_client: Any = None
_ssm_client: Any = None


def _get_secrets_client() -> Any:
    """Get or create Secrets Manager client."""
    global _secrets_client
    if _secrets_client is None:
        _secrets_client = boto3.client("secretsmanager")
    return _secrets_client


def _get_ssm_client() -> Any:
    """Get or create SSM client."""
    global _ssm_client
    if _ssm_client is None:
        _ssm_client = boto3.client("ssm")
    return _ssm_client


def get_secret(
    secret_name: str,
    cache_ttl: int = 300,
    *,
    parse_json: bool = True,
) -> Any:
    """Get a secret from Secrets Manager with in-memory caching.

    Args:
        secret_name: Secret name or ARN.
        cache_ttl: Cache TTL in seconds (default 5 minutes).
        parse_json: Whether to parse the secret as JSON (default True).

    Returns:
        Secret value (dict if JSON, string otherwise).

    Raises:
        ClientError: If the secret cannot be retrieved.
    """
    now = time.time()

    # Check cache
    if secret_name in _secret_cache:
        value, expires_at = _secret_cache[secret_name]
        if now < expires_at:
            return value

    # Fetch from Secrets Manager
    client = _get_secrets_client()
    response = client.get_secret_value(SecretId=secret_name)
    secret_string = response["SecretString"]

    if parse_json:
        try:
            value = json.loads(secret_string)
        except json.JSONDecodeError:
            value = secret_string
    else:
        value = secret_string

    # Cache
    _secret_cache[secret_name] = (value, now + cache_ttl)
    return value


def get_ssm_parameter(
    name: str,
    cache_ttl: int = 300,
    *,
    decrypt: bool = False,
) -> str:
    """Get a parameter from SSM Parameter Store with in-memory caching.

    Args:
        name: Parameter name (full path).
        cache_ttl: Cache TTL in seconds (default 5 minutes).
        decrypt: Whether to decrypt SecureString parameters.

    Returns:
        Parameter value string.

    Raises:
        ClientError: If the parameter cannot be retrieved.
    """
    now = time.time()

    # Check cache
    if name in _ssm_cache:
        value, expires_at = _ssm_cache[name]
        if now < expires_at:
            return value

    # Fetch from SSM
    client = _get_ssm_client()
    response = client.get_parameter(Name=name, WithDecryption=decrypt)
    value = response["Parameter"]["Value"]

    # Cache
    _ssm_cache[name] = (value, now + cache_ttl)
    return value


def get_ssm_parameter_optional(
    name: str,
    default: str = "",
    *,
    cache_ttl: int = 300,
    decrypt: bool = False,
) -> str:
    """Get an SSM parameter, returning ``default`` when it is missing or unreadable.

    Unlike :func:`get_ssm_parameter`, this never raises. A parameter that does not
    exist yet — e.g. one written by a stack that deploys *after* the reader — or any
    access error yields ``default`` instead of a ``ClientError``. Empty / whitespace
    values also collapse to ``default``. Successful reads are cached (via
    :func:`get_ssm_parameter`); misses are not cached, so a value that appears later
    is picked up on the next call.

    Args:
        name: Parameter name (full path). Blank/empty returns ``default`` immediately
            without an API call.
        default: Value returned when the parameter is missing / blank / unreadable.
        cache_ttl: Cache TTL in seconds for a successful read (default 5 minutes).
        decrypt: Whether to decrypt SecureString parameters.

    Returns:
        The parameter value, or ``default``.
    """
    if not name or not name.strip():
        return default
    try:
        value = get_ssm_parameter(name, cache_ttl=cache_ttl, decrypt=decrypt)
    except Exception:
        # Missing parameter (ParameterNotFound), access denied, throttling, etc.
        return default
    value = (value or "").strip()
    return value or default


def resolve_env_or_ssm(
    value_env: str,
    ssm_path_env: str,
    *,
    default: str = "",
    cache_ttl: int = 300,
    decrypt: bool = False,
) -> str:
    """Resolve a config value from a direct env var, falling back to SSM at runtime.

    Prefers the literal value in ``os.environ[value_env]`` (used by tests and by any
    caller that injects the resolved value directly). When that is unset/blank, treats
    ``os.environ[ssm_path_env]`` as an SSM parameter *path* and reads it at runtime via
    :func:`get_ssm_parameter_optional`, tolerating a not-yet-created parameter (written
    by a later-deploying stack) by returning ``default``.

    This is the runtime counterpart to passing an SSM *path* — rather than a deploy-time
    ``value_for_string_parameter`` result — as a Lambda environment variable. It decouples
    deploy ordering and avoids the CloudFormation "Unable to fetch parameters [...] from
    parameter store for this account" failure that occurs when the value's producer stack
    has not run yet (or never runs, for an optional feature).

    Args:
        value_env: Env var holding the literal value (checked first).
        ssm_path_env: Env var holding the SSM parameter path (fallback).
        default: Value returned when neither source yields a value.
        cache_ttl: Cache TTL in seconds for a successful SSM read.
        decrypt: Whether to decrypt SecureString parameters.

    Returns:
        The resolved value, or ``default``.
    """
    direct = os.environ.get(value_env, "").strip()
    if direct:
        return direct
    path = os.environ.get(ssm_path_env, "").strip()
    return get_ssm_parameter_optional(path, default, cache_ttl=cache_ttl, decrypt=decrypt)


def get_env(
    name: str,
    default: str | None = None,
    *,
    required: bool = False,
) -> str:
    """Get an environment variable with optional required check.

    Args:
        name: Environment variable name.
        default: Default value if not set.
        required: If True, raises ValueError when not set.

    Returns:
        Environment variable value.

    Raises:
        ValueError: If required=True and variable is not set.
    """
    value = os.environ.get(name, default)
    if required and not value:
        raise ValueError(
            f"Required environment variable '{name}' is not set. Check your Lambda configuration."
        )
    return value or ""


def get_env_int(name: str, default: int = 0) -> int:
    """Get an environment variable as an integer.

    Args:
        name: Environment variable name.
        default: Default value if not set or not parseable.

    Returns:
        Integer value.
    """
    value = os.environ.get(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def get_env_bool(name: str, default: bool = False) -> bool:
    """Get an environment variable as a boolean.

    Truthy values: "true", "1", "yes", "on" (case-insensitive).

    Args:
        name: Environment variable name.
        default: Default value if not set.

    Returns:
        Boolean value.
    """
    value = os.environ.get(name)
    if value is None:
        return default
    return value.lower() in ("true", "1", "yes", "on")


def get_feature_flag(flag_name: str, default: bool = False) -> bool:
    """Check a simple feature flag from environment or SSM.

    First checks env var FEATURE_{FLAG_NAME} (uppercase), then falls
    back to SSM parameter if configured.

    Args:
        flag_name: Feature flag name (e.g., "new_search").
        default: Default value if flag is not set.

    Returns:
        Boolean flag value.
    """
    # Check environment variable first (fastest)
    env_name = f"FEATURE_{flag_name.upper()}"
    env_value = os.environ.get(env_name)
    if env_value is not None:
        return env_value.lower() in ("true", "1", "yes", "on")

    return default


def clear_caches() -> None:
    """Clear all in-memory caches. Useful for testing."""
    _secret_cache.clear()
    _ssm_cache.clear()
