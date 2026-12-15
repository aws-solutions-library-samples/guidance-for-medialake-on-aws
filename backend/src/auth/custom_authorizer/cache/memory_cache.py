"""In-memory cache (L1) for Lambda container reuse."""

from cachetools import TTLCache

from models import CacheEntry


class MemoryCache:
    """In-memory cache for authorization decisions (L1 cache)."""

    def __init__(self, maxsize: int = 1000, ttl: int = 300):
        """Initialize memory cache.

        Args:
            maxsize: Maximum number of cache entries
            ttl: Time to live in seconds (default: 5 minutes)
        """
        self._cache: TTLCache = TTLCache(maxsize=maxsize, ttl=ttl)

    def get(self, cache_key: str) -> CacheEntry | None:
        """Get cached authorization decision.

        Args:
            cache_key: Cache key

        Returns:
            CacheEntry if found, None otherwise
        """
        entry = self._cache.get(cache_key)
        if entry:
            return CacheEntry(**entry)
        return None

    def set(self, cache_key: str, entry: CacheEntry) -> None:
        """Store authorization decision in cache.

        Args:
            cache_key: Cache key
            entry: Cache entry to store
        """
        self._cache[cache_key] = entry.model_dump()

    def delete(self, cache_key: str) -> None:
        """Delete cache entry.

        Args:
            cache_key: Cache key to delete
        """
        if cache_key in self._cache:
            del self._cache[cache_key]

    def clear(self) -> None:
        """Clear all cache entries."""
        self._cache.clear()

    def size(self) -> int:
        """Get current cache size.

        Returns:
            Number of entries in cache
        """
        return len(self._cache)


def build_cache_key(
    tenant_id: str,
    principal_type: str,
    principal_id: str,
    action: str,
    resource_type: str,
    resource_id: str,
    resource_attributes: dict | None = None,
) -> str:
    """Build cache key for authorization decision.

    Format: auth:v2:{tenantId}:{principalType}:{principalId}:{action}:{resourceType}:{resourceId}

    Correct invalidation: once resolved resource attributes
    (real ``owner`` / true resource ``tenant_id``) become decision inputs, the key
    MUST reflect them, otherwise a changed ``owner`` would silently reuse a stale
    ALLOW until TTL even after the resolver re-fetched the new value. We append a
    single attribute-fingerprint SEGMENT (never a reordering, so the format stays
    backward-compatible): the base key is unchanged when no resolved attributes are
    supplied (list/create/``/me``/unmodelled decisions), and gains a
    ``:attr:{resourceTenant}:{owner}`` suffix when they are. A collection decision also
    gains ``:acc:{rowFingerprint}:{level}`` (see :func:`_access_segment`).

    Args:
        tenant_id: Tenant identifier (the principal's claim tenant)
        principal_type: Type of principal (user, service, api_key)
        principal_id: Principal identifier
        action: Action being performed
        resource_type: Type of resource
        resource_id: Resource identifier
        resource_attributes: Optional resolved resource attributes
            (``{"tenant_id": ..., "owner": ...}``) that vary the decision.

    Returns:
        Cache key string
    """
    base = (
        f"auth:v2:{tenant_id}:{principal_type}:{principal_id}:"
        f"{action}:{resource_type}:{resource_id}"
    )
    if not resource_attributes:
        return base
    fingerprint = _attribute_fingerprint(resource_attributes)
    key = f"{base}:attr:{fingerprint}" if fingerprint else base
    access = _access_segment(resource_attributes)
    return f"{key}:acc:{access}" if access else key


def _access_segment(resource_attributes: dict) -> str:
    """``{fingerprint}:{level}`` for a collection decision, else ``""``.

    The fingerprint is the id, version and path version of every projection row the level
    was computed from. A grant, owner, parent or status change bumps a version and a move
    bumps the path version, so any fact the decision used changes the key. The level is
    in the key too: the caller's teams and a grant's expiry change it without changing a
    row. Both are needed; a missing fingerprint yields no segment, so the key never claims
    a freshness it cannot prove.
    """
    fingerprint = resource_attributes.get("access_fingerprint")
    level = resource_attributes.get("access_level")
    if not (isinstance(fingerprint, str) and fingerprint and isinstance(level, str) and level):
        return ""
    return f"{fingerprint}:{level}"


def _attribute_fingerprint(resource_attributes: dict) -> str:
    """Stable fingerprint of the resolved attributes that vary a decision.

    Reads the resource ``tenant_id`` and ``owner`` in both the plain shape
    (``{"owner": "u"}``) and the AVP-typed shapes (``{"tenant_id": {"string": ...}}``,
    ``{"owner": {"entityIdentifier": {"entityId": ...}}}``) so the key is identical
    regardless of which shape the caller used. Returns ``""`` when neither is
    present (base key unchanged).
    """

    def _scalar(value: object) -> str:
        if isinstance(value, dict):
            ident = value.get("entityIdentifier", value)
            if isinstance(ident, dict):
                inner = ident.get("entityId") or ident.get("string") or ident.get("String")
                return str(inner) if inner else ""
            return ""
        return str(value) if value not in (None, "") else ""

    resource_tenant = _scalar(resource_attributes.get("tenant_id"))
    owner = _scalar(resource_attributes.get("owner"))
    if not resource_tenant and not owner:
        return ""
    return f"{resource_tenant}:{owner}"
