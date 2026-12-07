"""Tenant display client — how the Users self-service routes read tenant names and logos.

The tenant switcher renders a name and a logo for every tenant the signed-in user
belongs to. Those fields live on the tenants domain's CONFIG item
(``PK=TENANT#{id}, SK=CONFIG``, ``backend/src/tenants/infra/repository.py``), so this
service reads them through ``GET /tenants/{id}/display`` rather than out of that
domain's table — cross-domain reads go over the signed API, which is the rule in
``AGENTS.md``. An earlier fix wired
the config table and a ``dynamodb:GetItem`` grant into the calling Lambda instead; it
rendered the right chip and gave this service standing IAM access to another domain's
data.

Two headers must be inside the SigV4 signed set, so both are applied BEFORE
``add_auth``:

* ``X-Source-Service: users-service`` — resolved by the authorizer's IAM strategy to
  the ``SERVICE#users-service`` registry item, which grants ``tenants.display:read``
  among a few narrow reads (``_seed_service_registry`` in ``infra/stacks/api_stack.py``).
  ``execute-api:Invoke`` on the method ARN is the network gate; that capability is the
  authority. Both are required.
* ``X-Tenant-ID`` — the IAM strategy *requires* it and denies the call outright when
  absent (it no longer defaults an omitted tenant to the reserved ``system``
  partition). Sent as the tenant being asked about, which is always one the caller is
  a member of: every call site resolves ids from this service's own
  ``USER#{id}/MEMBERSHIP#TENANT#{tid}`` records first.

**Degrades, never fails.** Every caller of ``get_tenant_display`` treats ``None`` as
"no display record" and falls back to the raw tenant id, which is what the UI showed
before any of this. A switcher that renders an id is bad; a ``GET /me`` that
500s because a logo lookup timed out is worse. Failures are logged at WARNING with
the reason, so the id-in-the-chip symptom is diagnosable rather than silent — that
silence is exactly what let the original defect sit unnoticed.

**Latency.** A cross-domain read cannot be free — that is the cost of the boundary, and
it is paid instead of a single-digit-millisecond DynamoDB GetItem. Three things keep it
to the minimum:

* **One round trip, not N.** ``GET /me/tenants`` renders a row per membership, so the
  per-id route would cost one signed request per tenant. Callers call :meth:`prime`
  with every id they are about to need; it issues ONE batched request
  (``GET /tenants/displays?ids=...``) and fills the cache, after which each
  ``get_tenant_display`` is an in-memory hit. A per-id fetch remains as the fallback
  for the single-tenant routes, where a batch would be the same one request.
* **No handshake on a warm container.** The HTTP session is module-level, so the TCP +
  TLS handshake is paid once per execution environment rather than once per lookup —
  on a multi-tenant switcher that was the dominant cost, not the request itself.
* **Nothing at all on a repeat.** Results are cached per container for five minutes
  (negatives for thirty seconds), so a warm container serves the switcher with no
  network calls while still picking up a rename or rebrand within minutes.

What remains is one round trip on a cold container, which is irreducible without
reintroducing the boundary violation or adding a shared cache tier.

The users half of the tenant display-name path.
"""

from __future__ import annotations

import os
import time
from typing import Any

from aws_lambda_powertools import Logger

logger = Logger(child=True)

__all__ = [
    "TenantDisplayClient",
    "get_tenant_display_client",
    "reset_tenant_display_client",
]

_SIGV4_SERVICE = "execute-api"
_SOURCE_SERVICE = "users-service"
_ENDPOINT_ENV = "PLATFORM_API_BASE_URL"

# Short by design: this is a display lookup on the critical path of GET /me.
# A slow tenants API must not be what makes the profile route time out.
_DEFAULT_TIMEOUT_SECONDS = 3.0

# Bounded per-container cache. A user belongs to a handful of tenants; the cap only
# exists so a pathological membership list cannot grow this without limit.
_MAX_CACHE_ENTRIES = 64

# Must not exceed the route's own MAX_BATCH_IDS (50) — a larger chunk is a 400.
_MAX_BATCH_IDS = 50

# How long a cached answer is served. Without an expiry, a renamed or rebranded
# tenant kept its old name and logo until the Lambda container was recycled (hours),
# and a tenant id looked up before its display record existed rendered as a raw id
# for as long. Misses are re-asked sooner than hits.
_HIT_TTL_SECONDS = 300.0
_MISS_TTL_SECONDS = 30.0


class TenantDisplayClient:
    """Reads tenant display records from the tenants domain over the signed API.

    Args:
        endpoint: Shared API root including stage (e.g.
            ``https://{api}.execute-api.{region}.amazonaws.com/v1``). Defaults to
            ``PLATFORM_API_BASE_URL``.
        timeout_seconds: Per-request timeout.
        transport: Injected callable ``(url, headers, timeout) -> (status, json)``
            for tests, so the suite needs no network, botocore or requests.
    """

    def __init__(
        self,
        endpoint: str | None = None,
        *,
        timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
        transport: Any = None,
    ) -> None:
        self._endpoint = (endpoint or os.environ.get(_ENDPOINT_ENV, "") or "").rstrip("/")
        self._timeout = timeout_seconds
        self._transport = transport
        # tenant id -> (record or None, monotonic expiry)
        self._cache: dict[str, tuple[dict[str, Any] | None, float]] = {}

    def _cached(self, tenant_id: str) -> tuple[bool, dict[str, Any] | None]:
        """``(True, record)`` for a live entry; ``(False, None)`` when absent or expired."""
        entry = self._cache.get(tenant_id)
        if entry is None:
            return False, None
        record, expires = entry
        if time.monotonic() >= expires:
            del self._cache[tenant_id]
            return False, None
        return True, record

    def _store(self, tenant_id: str, record: dict[str, Any] | None) -> None:
        if tenant_id not in self._cache and len(self._cache) >= _MAX_CACHE_ENTRIES:
            # Drop expired entries before refusing; a full cache of stale names must
            # not stop fresh ones from being cached.
            now = time.monotonic()
            for key in [k for k, (_r, exp) in self._cache.items() if exp <= now]:
                del self._cache[key]
            if len(self._cache) >= _MAX_CACHE_ENTRIES:
                return
        ttl = _HIT_TTL_SECONDS if record else _MISS_TTL_SECONDS
        self._cache[tenant_id] = (record, time.monotonic() + ttl)

    def prime(self, tenant_ids: list[str]) -> None:
        """Resolve every id in ``tenant_ids`` in ONE request, into the cache.

        Call this before a loop that will ask for several tenants — it is the
        difference between one round trip and one per row. Ids already cached are not
        re-requested, so priming twice in a request is free.

        Every failure is swallowed: priming is an optimisation, and a failed batch
        simply leaves :meth:`get_tenant_display` to fall back to per-id fetches (and,
        failing those, to the raw id). It must never be the reason a route errors.
        """
        wanted = []
        seen = set()
        for tenant_id in tenant_ids:
            tenant_id = (tenant_id or "").strip()
            if tenant_id and not self._cached(tenant_id)[0] and tenant_id not in seen:
                seen.add(tenant_id)
                wanted.append(tenant_id)

        if not wanted or not self._endpoint:
            return

        for start in range(0, len(wanted), _MAX_BATCH_IDS):
            chunk = wanted[start : start + _MAX_BATCH_IDS]
            for tenant_id, record in self._fetch_many(chunk).items():
                self._store(tenant_id, record)

    def get_tenant_display(self, tenant_id: str) -> dict[str, Any] | None:
        """Fetch a tenant's display record, or ``None`` when it cannot be read.

        Served from the cache when :meth:`prime` already covered this id — which is
        the intended path for the multi-tenant routes. Falls back to a single request
        otherwise.

        ``None`` covers every failure mode — unconfigured endpoint, 4xx, 5xx,
        timeout, malformed body — because the caller's response to all of them is
        identical: show the tenant id. Distinguishing them in the return type would
        put a branch on every call site that no call site would use differently.

        Returns:
            ``{"tenantId", "name", "isDefault", "branding": {...}}`` or ``None``.
        """
        tenant_id = (tenant_id or "").strip()
        if not tenant_id:
            return None

        hit, record = self._cached(tenant_id)
        if hit:
            return record

        record = self._fetch_one(tenant_id)

        # Cache negatives too (briefly) — a tenant with no record would otherwise be
        # re-fetched once per switcher row, on every request.
        self._store(tenant_id, record)
        return record

    # -- internals ---------------------------------------------------------

    def _fetch_many(self, tenant_ids: list[str]) -> dict[str, dict[str, Any] | None]:
        """Batch fetch. Returns a record (or ``None``) for EVERY requested id.

        Absent ids map to ``None`` so they are cached as negatives — the route omits
        unknown tenants rather than erroring, and re-asking for them on the next row
        would defeat the batch.
        """
        url = f"{self._endpoint}/tenants/displays?ids={','.join(tenant_ids)}"
        payload = self._get(url, tenant_ids[0], f"batch of {len(tenant_ids)}")
        resolved: dict[str, dict[str, Any] | None] = dict.fromkeys(tenant_ids)
        if payload is None:
            # Leave every id UNRESOLVED (absent from the result) rather than caching a
            # batch failure as N negatives — that would turn one transient error into
            # a container-lifetime of tenant ids rendering as UIDs.
            return {}
        body = payload.get("data", payload) if isinstance(payload, dict) else {}
        items = body.get("items", []) if isinstance(body, dict) else []
        for item in items:
            if isinstance(item, dict) and item.get("tenantId") and item.get("name"):
                resolved[str(item["tenantId"])] = item
        return resolved

    def _fetch_one(self, tenant_id: str) -> dict[str, Any] | None:
        url = f"{self._endpoint}/tenants/{tenant_id}/display"
        payload = self._get(url, tenant_id, tenant_id)
        if payload is None:
            return None
        record = payload.get("data", payload) if isinstance(payload, dict) else None
        if not isinstance(record, dict) or not record.get("name"):
            logger.warning(
                "Tenant display response carried no name",
                extra={"tenant_id": tenant_id},
            )
            return None
        return record

    def _get(self, url: str, tenant_header: str, subject: str) -> dict[str, Any] | None:
        """Signed GET returning the decoded body, or ``None`` on any failure."""
        if not self._endpoint:
            # Not an error worth raising, but silence here is what made the original
            # defect invisible: the chip showed a UID and nothing said why.
            logger.warning(
                "Tenant display lookup skipped: no platform API endpoint configured",
                extra={"subject": subject, "env_var": _ENDPOINT_ENV},
            )
            return None

        headers = {
            "X-Source-Service": _SOURCE_SERVICE,
            # The IAM strategy REQUIRES a tenant and denies the call when it is absent.
            # On a batch this is one of the requested tenants — all of which the caller
            # is a member of, having read them from its own membership records.
            "X-Tenant-ID": tenant_header,
        }

        try:
            status, payload = (self._transport or self._signed_get)(url, headers, self._timeout)
        except Exception as exc:  # noqa: BLE001 — a display lookup never fails a request
            logger.warning(
                "Tenant display lookup failed",
                extra={"subject": subject, "error": str(exc)},
            )
            return None

        if status != 200:
            # 403 here means the capability or the execute-api grant is missing, which
            # is a deploy-time fault and reads like a missing tenant unless named.
            logger.warning(
                "Tenant display lookup returned non-200",
                extra={"subject": subject, "status_code": status},
            )
            return None
        return payload if isinstance(payload, dict) else None

    @staticmethod
    def _signed_get(
        url: str, headers: dict[str, str], timeout: float
    ) -> tuple[int, dict[str, Any]]:
        """SigV4 (``execute-api``) signed GET over the shared keep-alive session.

        Imports are lazy — a container that never renders a tenant name pays nothing
        for botocore/requests here.
        """
        import boto3
        from botocore.awsrequest import AWSRequest

        from shared_utilities.service_signing import sign_platform_request

        session = boto3.Session()
        credentials = session.get_credentials()
        region = session.region_name or os.environ.get("AWS_REGION", "us-east-1")

        request = AWSRequest(method="GET", url=url, headers=dict(headers))
        if credentials is not None:
            sign_platform_request(
                request, credentials=credentials.get_frozen_credentials(), region=region
            )

        response = _http_session().get(url, headers=dict(request.headers), timeout=timeout)
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        return response.status_code, payload


_session: Any = None


def _http_session() -> Any:
    """Module-level ``requests.Session`` — connection reuse across lookups.

    Without it every lookup pays a fresh TCP + TLS handshake to API Gateway, which on
    a multi-tenant switcher costs more than the requests themselves. The session is
    per execution environment, which is exactly the lifetime a keep-alive connection
    can be reused for.
    """
    global _session
    if _session is None:
        import requests

        _session = requests.Session()
    return _session


_client: TenantDisplayClient | None = None


def get_tenant_display_client() -> TenantDisplayClient:
    """Process-wide client, so the per-container cache is actually shared."""
    global _client
    if _client is None:
        _client = TenantDisplayClient()
    return _client


def reset_tenant_display_client() -> None:
    """Drop the cached client (test seam)."""
    global _client
    _client = None
