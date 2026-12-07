"""JWKS (JSON Web Key Set) fetching and caching utilities."""

from typing import Any

import requests
from aws_lambda_powertools import Logger
from cachetools import TTLCache

logger = Logger(child=True)

# Global cache for JWKS (per Lambda container)
_jwks_cache: TTLCache = TTLCache(maxsize=10, ttl=3600)  # 1 hour TTL


def get_jwks(user_pool_id: str, region: str) -> dict[str, Any]:
    """Fetch JWKS from Cognito User Pool.

    Args:
        user_pool_id: Cognito User Pool ID
        region: AWS region

    Returns:
        JWKS document

    Raises:
        Exception: If JWKS fetch fails
    """
    cache_key = f"{region}:{user_pool_id}"

    # Check cache
    if cache_key in _jwks_cache:
        logger.debug("JWKS cache hit", extra={"user_pool_id": user_pool_id})
        return _jwks_cache[cache_key]

    # Fetch from Cognito
    jwks_url = f"https://cognito-idp.{region}.amazonaws.com/{user_pool_id}/.well-known/jwks.json"

    logger.info("Fetching JWKS from Cognito", extra={"url": jwks_url})

    try:
        response = requests.get(jwks_url, timeout=5)
        response.raise_for_status()
        jwks = response.json()

        # Cache the JWKS
        _jwks_cache[cache_key] = jwks

        logger.info("JWKS fetched and cached successfully")
        return jwks

    except requests.RequestException as e:
        logger.error("Failed to fetch JWKS", extra={"error": str(e), "url": jwks_url})
        raise Exception(f"Failed to fetch JWKS: {e}")


def get_public_key(jwks: dict[str, Any], kid: str) -> dict[str, Any] | None:
    """Get public key from JWKS by key ID.

    Args:
        jwks: JWKS document
        kid: Key ID from JWT header

    Returns:
        Public key dict or None if not found
    """
    keys = jwks.get("keys", [])
    for key in keys:
        if key.get("kid") == kid:
            return key
    return None


def clear_jwks_cache() -> None:
    """Clear JWKS cache (useful for testing)."""
    global _jwks_cache
    _jwks_cache.clear()
    logger.info("JWKS cache cleared")
