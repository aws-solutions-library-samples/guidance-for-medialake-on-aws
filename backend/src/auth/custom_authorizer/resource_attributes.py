"""Decision-time resource-attribute resolver for the custom authorizer.

Resolve a resource's REAL ``owner`` and
true ``tenant_id`` at decision time so ABAC (Cedar) decisions evaluate against
actual data instead of the claim fallback.

The resolver is the missing half of ABAC: ``avp_client._call_avp`` already
*consumes* ``resource_attributes`` (a caller-supplied resource ``tenant_id`` via
``_extract_resource_tenant``) but nobody *populates* it, so ``owner`` is omitted
and the resource tenant always defaults to the claim tenant. This module does the
fetch those prior stories deferred:

  * bounded by an explicit botocore read/connect **timeout** (the AVP client's
    default botocore config is unbounded — ``avp_client.py``),
  * executed **through a circuit breaker** (bundle-vendored ``resilience`` copy),
  * **fail-closed** on every failure mode (timeout / breaker-open / not-found /
    error / missing-required-attribute) — the resolver NEVER falls back to the
    claim tenant or an omitted-owner-that-permits on failure,
  * and **cached** (L1 in-process + L4 DynamoDB) so a warm decision does not
    re-fetch, with bounded-TTL invalidation (L1 300 s / L4 3600 s).

**Bundle-local, no layer imports.** Like ``avp_client``/``audit_emitter``, the
authorizer is a self-contained ``Code.from_asset()`` bundle and cannot import the
shared layer or any domain repository, so the resource-row key format and DynamoDB
access are inlined here.

**Data-model reality (verified against each domain's repository, not assumed).**
The tenant is embedded in every resource row's partition key, so a point-read
built from the CLAIM tenant is inherently tenant-safe: a cross-tenant id simply is
not in the caller's partition and reads as not-found -> DENY. Fetch specs
exist only for resource types that actually persist a row:

  * Asset    — table ``ASSETS_TABLE_NAME``, ``PK = TENANT#{t}#ASSET#{id}``,
               ``SK = META#CORE``; stores ``tenant_id``. There is NO ``owner``
               column on the asset core row (closest is ``created_by``), so the
               resolver resolves the true tenant and leaves ``owner`` unresolved
               (``OwnerFullAccessPolicyV2`` stays honestly dormant for assets —
               the guarded ``resource has owner`` evaluates false). This is a
               deliberate omission; we do NOT fabricate an owner.
  * Pipeline — table ``PIPELINES_TABLE_NAME``, ``PK = TENANT#{t}``,
               ``SK = PIPELINE#{id}``; stores ``tenant_id`` AND ``owner_id`` —
               so both the true tenant and the real owner are resolved, finally
               enabling ``OwnerFullAccessPolicyV2`` to fire for pipeline owners.
  * Collection — table ``COLLECTIONS_TABLE_NAME``,
               ``PK = TENANT#{t}#COLLECTION#{id}``, ``SK = META#CORE``; resolves
               the user or team owner and the sharing maps.
  * Any other type (for example Review) has no fetch spec. It is treated as
               "unmodelled" (no fetch needed, call AVP as before); turning it
               into a DENY would break legitimate traffic. When a backing table
               is added, register a ``_FetchSpec`` here.

Every *attempted* fetch is strictly fail-closed; only "nothing to fetch" is a
pass-through (never a deny). The guardrail
(``tests/guardrails/test_resource_fetch_fail_closed.py``) locks this contract.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.config import Config
from botocore.exceptions import ClientError, ConnectTimeoutError, ReadTimeoutError

from resilience import CircuitBreaker, CircuitBreakerConfig, CircuitBreakerOpenError

logger = Logger(child=True)

# ---------------------------------------------------------------------------
# Timeout + circuit-breaker tunables (decisions — recorded here in code,
# NOT in infra, so the hot-path bound travels with the resolver).
# ---------------------------------------------------------------------------

# botocore timeout for the resource-row read. The AVP client's boto3 client uses
# DEFAULT botocore timeouts (unbounded-ish: 60s connect / 60s read) — a dependency
# slowdown there can stall the auth hot path. This fetch is bounded well under the
# Lambda ``timeout=10s``: sub-second connect + read, and NO SDK retries (a retry
# would multiply the worst-case latency on the hot path; the circuit breaker, not
# botocore, owns failure handling). No design doc pins the attribute-fetch timeout
# — these are local decisions.
_CONNECT_TIMEOUT_SECONDS = 0.3
_READ_TIMEOUT_SECONDS = 0.8
_FETCH_BOTO_CONFIG = Config(
    connect_timeout=_CONNECT_TIMEOUT_SECONDS,
    read_timeout=_READ_TIMEOUT_SECONDS,
    retries={"max_attempts": 0},
)

# Circuit-breaker profile: the design doc's DynamoDB profile
# (``auth-service-architecture.md`` — failure_threshold=5, recovery_timeout=15s,
# half_open=5) is the closest fit for a resource-row read. Instantiated at MODULE
# scope so breaker state persists across warm Lambda invocations (mirrors the
# shared ``satellite_client`` module-singleton pattern).
_BREAKER_CONFIG = CircuitBreakerConfig(
    failure_threshold=5,
    recovery_timeout_seconds=15,
    half_open_requests=5,
)
_BREAKER = CircuitBreaker("resource-attribute-fetch", _BREAKER_CONFIG)

# Attribute cache TTLs — kept consistent with the decision cache (L1 300 s /
# L4 3600 s). This bounded window IS the invalidation contract: a changed
# resolved attribute cannot serve a stale ALLOW beyond it.
_L1_TTL_SECONDS = 300
_L4_TTL_SECONDS = 3600
_L1_MAXSIZE = 1000


# ---------------------------------------------------------------------------
# Fetch specs — the ONLY resource types with a persisted row to resolve. Keyed by
# the lowercased route noun that ``handler`` / ``_parse_method_arn`` produce.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _FetchSpec:
    """How to read one resource type's core row and where its attributes live.

    Attributes:
        table_env_var: env var holding the resource table name.
        pk_template: ``PK`` format string over ``{tenant}`` and ``{rid}``.
        sk_template: ``SK`` format string over ``{tenant}`` and ``{rid}``.
        owner_attribute: item attribute holding the real owner id, or ``None``
            when the row carries no owner (owner stays unresolved -> dormant).
        collection_literals: first-segment path words that are LITERAL
            sub-collections under the resource noun (e.g. ``GET
            /pipelines/executions`` lists executions across pipelines), NOT a
            concrete instance id. ``_parse_method_arn`` can't tell these apart
            from an id (it just takes everything after the noun), so without this
            the resolver would try to fetch a row keyed by the literal (e.g.
            ``PIPELINE#executions``), miss, and fail-close DENY a valid
            collection route. These words skip the fetch (NO_FETCH) — the
            route's coarse capability (e.g. ``pipelines:read``) is the gate.
    """

    table_env_var: str
    pk_template: str
    sk_template: str
    owner_attribute: str | None
    collection_literals: frozenset[str] = frozenset()
    # Item attributes carrying the team owner + additive
    # sharing maps. ``None`` (the default) means the type does not model that
    # facet, so the resolver leaves it unresolved (the matching Cedar permit stays
    # dormant). Registered for owner/share-aware types (collections, personal
    # assets).
    owner_team_attribute: str | None = None
    shared_users_attribute: str | None = None
    shared_teams_attribute: str | None = None


#: Literal sub-paths that exist under **every** resource noun, so they belong here
#: rather than being repeated in each ``_FetchSpec`` — a new spec cannot forget them.
#:
#: ``health`` is the case that forced this. Each domain serves ``GET /{domain}/health``,
#: which ``_parse_method_arn`` cannot distinguish from ``GET /{domain}/{id}``: the
#: resolver read ``resource_id = "health"``, tried to point-read ``ASSET#health`` /
#: ``PIPELINE#health``, missed, and fail-closed DENY'd. The effect on a live deployment
#: was that 20 of 22 domains' health routes answered and ``assets`` and ``pipelines``
#: returned 403 — exactly the domains with a registered fetch spec. Every other domain
#: worked, which is why it looked like a per-domain problem rather than this.
#:
#: Skipping the fetch does **not** open the route. The route table requires
#: ``platform.observability:read`` for every ``{domain}/health`` entry and that check
#: has already passed by the time the resolver runs; AVP is still called. All this
#: removes is a point-read for a row that was never going to exist.
_UNIVERSAL_COLLECTION_LITERALS = frozenset({"health"})

#: Literal sub-paths under ``/collections`` — NOT collection ids. Without this the
#: resolver fetched ``COLLECTION#favorites``, missed, and fail-closed DENY'd the
#: route (GET /collections/favorites, behind the dashboard's favourites widget,
#: was denied this way).
#:
#: Shared by the ``collections`` and ``collection`` specs rather than written out
#: twice: they must agree, and a set duplicated inline is one an addition lands in
#: only half of — which reproduces the original bug on whichever spelling was
#: missed.
#:
#: ``health`` is deliberately absent: ``_UNIVERSAL_COLLECTION_LITERALS`` already
#: covers it for every spec, and a test enforces it is not duplicated here.
_COLLECTION_PATH_LITERALS = frozenset(
    {
        "favorites",
        "shareable-principals",
        # The tenant-wide cover-art credits surface (presentation-art).
        "art-credits",
    }
)

# Verified against backend/src/{assets,pipelines}/infra: keys.py + repositories.py.
_FETCH_SPECS: dict[str, _FetchSpec] = {
    "assets": _FetchSpec(
        table_env_var="ASSETS_TABLE_NAME",
        pk_template="TENANT#{tenant}#ASSET#{rid}",
        sk_template="META#CORE",
        owner_attribute=None,  # asset core row has no owner column (only created_by)
        # Literal collection sub-paths under /assets — NOT asset ids. Without these
        # the resolver fetched e.g. ``ASSET#duplicate-review`` / ``ASSET#by-location``,
        # missed, and fail-closed DENY'd valid routes (the Duplicate Review surface;
        # by-location backs the connector Worker's
        # storage-state PATCH resolution and the Explorer registration column).
        #
        # ``comments`` backs GET /assets/comments/mentionable (the @mention picker).
        # Without it the resolver point-read ``ASSET#comments``, missed, and
        # fail-closed DENY'd — observed live on a test deployment as a 403 on the mention
        # autocomplete after the route itself became reachable.
        # ``provenance-declarations`` is the service-only PUT a writer (the Models
        # service's save) declares a stamp on before its bytes land; without it the
        # resolver read ``ASSET#provenance-declarations``, missed, and denied every
        # save (found on a test deployment). ``bulk`` backs POST /assets/bulk/trash; without it the
        # resolver read ``ASSET#bulk``, missed, and would deny every bulk trash.
        collection_literals=frozenset(
            {
                "bulk",
                "by-checksum",
                "by-location",
                "comments",
                "duplicate-review",
                "provenance-declarations",
                # POST /assets/previews (the show_assets MCP tool): a collection route.
                # Without it the resolver read ASSET#previews, missed, and denied every
                # call (found in a test deployment on its first live call).
                "previews",
                "resolve",
                # GET /assets/retrievals (the /me card): the caller's own list. Without
                # it the resolver read ASSET#retrievals, missed, and denied every call
                # (found on a test deployment on its first live call).
                "retrievals",
            }
        ),
    ),
    "asset": _FetchSpec(
        table_env_var="ASSETS_TABLE_NAME",
        pk_template="TENANT#{tenant}#ASSET#{rid}",
        sk_template="META#CORE",
        owner_attribute=None,
        # ``provenance-declarations`` is the service-only PUT a writer (the Models
        # service's save) declares a stamp on before its bytes land; without it the
        # resolver read ``ASSET#provenance-declarations``, missed, and denied every
        # save (found on a test deployment).
        collection_literals=frozenset(
            {
                "bulk",
                "by-checksum",
                "by-location",
                "comments",
                "duplicate-review",
                "provenance-declarations",
                # POST /assets/previews (the show_assets MCP tool): a collection route.
                # Without it the resolver read ASSET#previews, missed, and denied every
                # call (found in a test deployment on its first live call).
                "previews",
                "resolve",
                # GET /assets/retrievals (the /me card): the caller's own list. Without
                # it the resolver read ASSET#retrievals, missed, and denied every call
                # (found on a test deployment on its first live call).
                "retrievals",
            }
        ),
    ),
    "pipelines": _FetchSpec(
        table_env_var="PIPELINES_TABLE_NAME",
        pk_template="TENANT#{tenant}",
        sk_template="PIPELINE#{rid}",
        owner_attribute="owner_id",
        # ``POST /pipelines/executions|runnable|run-groups`` are cross-pipeline
        # collection routes (not ``/pipelines/{id}``). Without listing them here
        # the resolver would fetch ``PIPELINE#runnable`` etc., miss, and
        # fail-close DENY. Their coarse capability (``pipelines:read``) is the
        # gate; the agent-launch surface re-checks ``can_launch_via_agent``.
        # ``node-runs`` and ``prompt-references`` are the two service-facing
        # collection routes (``GET /pipelines/node-runs/{id}/verification`` — the
        # scope owners' execution-mode verifier — and ``GET
        # /pipelines/prompt-references/{promptId}`` — the Prompt Service's archive
        # guard). Both are PUBLIC, capability-gated routes; there is no
        # ``/internal`` surface any more. Without these literals the resolver
        # fetched ``PIPELINE#node-runs`` / ``PIPELINE#prompt-references``, missed,
        # and fail-close denied the call.
        collection_literals=frozenset(
            {
                "executions",
                "node-runs",
                "prompt-references",
                "async-jobs",
                "circuits",
                "import",
                "replay-invalidations",
                "runnable",
                "run-groups",
                "validate",
            }
        ),
    ),
    "pipeline": _FetchSpec(
        table_env_var="PIPELINES_TABLE_NAME",
        pk_template="TENANT#{tenant}",
        sk_template="PIPELINE#{rid}",
        owner_attribute="owner_id",
        collection_literals=frozenset(
            {
                "executions",
                "node-runs",
                "prompt-references",
                "async-jobs",
                "circuits",
                "import",
                "replay-invalidations",
                "runnable",
                "run-groups",
                "validate",
            }
        ),
    ),
    # Collections adopt the ownership/sharing model. The core
    # row carries a user OR team owner + additive sharing maps (see
    # shared_utilities.resource_registry). Resolving them arms OwnerFullAccess /
    # OwnerTeamFullAccess / SharedResourceAccess. Owner may be a user (owner_id)
    # or a team (owner_team_id); both are resolved and passed as typed entities.
    "collections": _FetchSpec(
        table_env_var="COLLECTIONS_TABLE_NAME",
        pk_template="TENANT#{tenant}#COLLECTION#{rid}",
        sk_template="META#CORE",
        owner_attribute="owner_id",
        owner_team_attribute="owner_team_id",
        shared_users_attribute="shared_with_users",
        shared_teams_attribute="shared_with_teams",
        # Literal sub-paths under /collections — see _COLLECTION_PATH_LITERALS for
        # why this is a shared constant rather than written out per spec.
        collection_literals=_COLLECTION_PATH_LITERALS,
    ),
    "collection": _FetchSpec(
        table_env_var="COLLECTIONS_TABLE_NAME",
        pk_template="TENANT#{tenant}#COLLECTION#{rid}",
        sk_template="META#CORE",
        owner_attribute="owner_id",
        owner_team_attribute="owner_team_id",
        shared_users_attribute="shared_with_users",
        shared_teams_attribute="shared_with_teams",
        collection_literals=_COLLECTION_PATH_LITERALS,
    ),
}


# ---------------------------------------------------------------------------
# Resolver outcomes
# ---------------------------------------------------------------------------


class FetchStatus(Enum):
    """Result classification for a resolve() call."""

    # A resource that must not fetch (list/create "*", unmodelled type, /me).
    # NOT a failure — the caller must proceed to AVP exactly as today.
    NO_FETCH = "no_fetch"
    # The fetch succeeded and resolved the resource's real attributes.
    RESOLVED = "resolved"
    # Every fetch-failure mode. The caller MUST fail closed (DENY) — never
    # proceed to AVP with a claim-tenant fallback or an omitted owner.
    DENY_TIMEOUT = "deny_timeout"
    DENY_BREAKER_OPEN = "deny_breaker_open"
    DENY_NOT_FOUND = "deny_not_found"
    DENY_FETCH_ERROR = "deny_fetch_error"
    DENY_MISSING_ATTRIBUTE = "deny_missing_attribute"


# The DENY_* members, grouped so callers/tests can ask "is this fail-closed?"
_DENY_STATUSES = frozenset(
    {
        FetchStatus.DENY_TIMEOUT,
        FetchStatus.DENY_BREAKER_OPEN,
        FetchStatus.DENY_NOT_FOUND,
        FetchStatus.DENY_FETCH_ERROR,
        FetchStatus.DENY_MISSING_ATTRIBUTE,
    }
)


@dataclass
class ResourceAttributeOutcome:
    """Typed result of resolving a resource's decision-time attributes.

    On ``RESOLVED``: ``tenant_id`` is the resource's TRUE tenant and ``owner`` is
    the real owner id (or ``None`` when the row carries no owner). On any
    ``DENY_*``: the caller must short-circuit to a fail-closed DENY and pass
    ``reason`` to the audit trail. On ``NO_FETCH``: the caller proceeds to AVP
    without resource_attributes.
    """

    status: FetchStatus
    tenant_id: str | None = None
    owner: str | None = None
    reason: str | None = None
    # Resolved team owner + additive-sharing maps, when the
    # resource type models them (else empty/None → the matching Cedar permit is
    # dormant). ``owner_team`` is a team/group id; the shared lists are principal
    # ids (users) and team/group ids respectively.
    owner_team: str | None = None
    shared_with_users: list[str] = field(default_factory=list)
    shared_with_teams: list[str] = field(default_factory=list)
    # Declared-route authorization: a target's upload access (Connector /
    # UploadAlias ALLOWLIST rows), consumed by UploadTargetAccessPolicy.
    # ``open``: anyone holding uploads:create; ``restricted``: only the listed
    # users and teams; ``closed``: nobody. ``None`` for non-upload resources.
    upload_access: str | None = None
    upload_allowed_users: list[str] = field(default_factory=list)
    upload_allowed_teams: list[str] = field(default_factory=list)

    @property
    def is_deny(self) -> bool:
        """True when this outcome demands a fail-closed DENY."""
        return self.status in _DENY_STATUSES

    @property
    def is_resolved(self) -> bool:
        return self.status == FetchStatus.RESOLVED

    @property
    def is_no_fetch(self) -> bool:
        return self.status == FetchStatus.NO_FETCH

    @property
    def authority_scope(self) -> str | None:
        """The resource's authority scope, derived from ``owner``.

        The authorizer distinguishes **tenant-scoped** resources (shared tenant-wide, no
        individual owner — e.g. connector-ingested assets) from **owned**
        resources (a user/team owner; attribute-based sharing). The
        distinction is derived, not stored: a RESOLVED resource whose core row
        carries no owner is ``"tenant"``-scoped; one with a real owner is
        ``"owned"``. Only meaningful on a RESOLVED outcome — ``None`` otherwise
        (NO_FETCH resources are unmodelled / list-create; DENY_* short-circuit).

        Every resource is tenant-rooted regardless (``PK = TENANT#{tenantId}``)
        — this scope only classifies ownership *within* that tenant
        boundary, and access stays governed by the decision point either way.
        """
        if self.status != FetchStatus.RESOLVED:
            return None
        return "owned" if (self.owner or self.owner_team) else "tenant"


# ---------------------------------------------------------------------------
# Resolver
# ---------------------------------------------------------------------------


@dataclass
class _AttrCacheValue:
    """A resolved-attribute cache payload (success only — failures never cache)."""

    tenant_id: str
    owner: str | None
    owner_team: str | None = None
    shared_with_users: list[str] = field(default_factory=list)
    shared_with_teams: list[str] = field(default_factory=list)
    upload_access: str | None = None
    expires_at: float = field(default=0.0)


class ResourceAttributeResolver:
    """Fetches a resource's real owner + true tenant, fail-closed and cached.

    Instantiated once at module scope (see ``RESOLVER`` below) so the L1 cache and
    the shared circuit breaker persist across warm Lambda invocations.
    """

    def __init__(self) -> None:
        # Lazy boto3 resource (keeps import side-effect free — mirrors the
        # no-module-level-AWS-SDK guardrail the other bundle modules honor).
        self._dynamodb: Any = None
        # L1: manual-TTL dict. Deliberately NOT cachetools.TTLCache — handler-level
        # tests stub ``cachetools`` as a leaf module, and a manual TTL matches
        # dynamodb_cache.py's own manual-expiry style with no extra dependency.
        self._l1: dict[str, _AttrCacheValue] = {}
        # L4: DynamoDB on the AUTH table (already granted to the authorizer). A
        # resolved-attribute row, distinct from the CACHE#...#DECISION rows.
        self._auth_table_name = os.environ.get("AUTH_TABLE_NAME", "")
        self.breaker = _BREAKER

    # -- boto3 helpers ----------------------------------------------------

    def _resource(self) -> Any:
        if self._dynamodb is None:
            self._dynamodb = boto3.resource("dynamodb", config=_FETCH_BOTO_CONFIG)
        return self._dynamodb

    # -- cache keys -------------------------------------------------------

    @staticmethod
    def _attr_cache_key(tenant_id: str, resource_type: str, resource_id: str) -> str:
        # Namespaced away from the decision cache (auth:v2:...) so the two never
        # collide on the shared AUTH table.
        return f"rattr:v1:TENANT#{tenant_id}:{resource_type}:{resource_id}"

    # -- L1 --------------------------------------------------------------

    def _l1_get(self, key: str) -> _AttrCacheValue | None:
        value = self._l1.get(key)
        if value is None:
            return None
        if value.expires_at < time.time():
            del self._l1[key]
            return None
        return value

    def _l1_set(self, key: str, value: _AttrCacheValue) -> None:
        if len(self._l1) >= _L1_MAXSIZE and key not in self._l1:
            # Simple bound: drop an arbitrary entry. TTL keeps the set fresh; this
            # only guards unbounded growth across a long-lived warm container.
            self._l1.pop(next(iter(self._l1)), None)
        value.expires_at = time.time() + _L1_TTL_SECONDS
        self._l1[key] = value

    # -- L4 (DynamoDB on the AUTH table) ---------------------------------

    def _l4_get(self, key: str) -> _AttrCacheValue | None:
        if not self._auth_table_name:
            return None
        try:
            table = self._resource().Table(self._auth_table_name)
            resp = table.get_item(Key={"PK": f"RATTR#{key}", "SK": "ATTRIBUTES"})
            item = resp.get("Item")
            if not item:
                return None
            if int(item.get("ttl", 0)) < int(time.time()):
                return None
            return _AttrCacheValue(
                tenant_id=str(item["tenant_id"]),
                owner=(str(item["owner"]) if item.get("owner") else None),
                owner_team=(str(item["owner_team"]) if item.get("owner_team") else None),
                shared_with_users=[str(u) for u in item.get("shared_with_users", [])],
                shared_with_teams=[str(t) for t in item.get("shared_with_teams", [])],
                upload_access=(str(item["upload_access"]) if item.get("upload_access") else None),
            )
        except Exception as e:  # L4 is best-effort — never let it change the outcome
            logger.warning("Attribute L4 cache read failed", extra={"error": str(e)})
            return None

    def _l4_set(self, key: str, value: _AttrCacheValue) -> None:
        if not self._auth_table_name:
            return
        try:
            table = self._resource().Table(self._auth_table_name)
            item: dict[str, Any] = {
                "PK": f"RATTR#{key}",
                "SK": "ATTRIBUTES",
                "tenant_id": value.tenant_id,
                "ttl": int(time.time()) + _L4_TTL_SECONDS,
            }
            if value.owner:
                item["owner"] = value.owner
            if value.owner_team:
                item["owner_team"] = value.owner_team
            if value.shared_with_users:
                item["shared_with_users"] = value.shared_with_users
            if value.shared_with_teams:
                item["shared_with_teams"] = value.shared_with_teams
            if value.upload_access:
                item["upload_access"] = value.upload_access
            table.put_item(Item=item)
        except Exception as e:  # best-effort
            logger.warning("Attribute L4 cache write failed", extra={"error": str(e)})

    # -- the fetch itself (breaker-wrapped, timeout-bounded) -------------

    def _get_item(self, table_name: str, key: dict[str, str]) -> dict[str, Any] | None:
        """Raw point read. Runs under the module breaker + botocore timeout."""
        table = self._resource().Table(table_name)
        resp = table.get_item(Key=key, ConsistentRead=True)
        return resp.get("Item")

    # -- public API -------------------------------------------------------

    def resolve(
        self,
        resource_type: str,
        resource_id: str,
        claim_tenant_id: str,
    ) -> ResourceAttributeOutcome:
        """Resolve a resource's real owner + true tenant at decision time.

        Args:
            resource_type: route noun from ``_parse_method_arn`` (e.g. "assets").
            resource_id: concrete resource id, or ``"*"`` for list/create routes.
            claim_tenant_id: the principal's claim tenant — used to BUILD the
                point-read key (tenant is embedded in the PK), never as a
                fail-open fallback.

        Returns:
            ResourceAttributeOutcome — NO_FETCH (proceed to AVP as today),
            RESOLVED (pass resource_attributes), or a DENY_* (fail closed).
        """
        rtype = (resource_type or "").lower()

        # --- Skip fetch when there is nothing to fetch (NOT a deny) ---------
        # list/create routes carry no concrete resource id.
        if resource_id == "*" or not resource_id:
            return ResourceAttributeOutcome(status=FetchStatus.NO_FETCH)
        # /me is remapped to UserProfile upstream (user_id == principal already
        # known); and any type without a persisted row (Collection/Review/unknown)
        # is unmodelled — proceed to AVP exactly as today.
        spec = _FETCH_SPECS.get(rtype)
        if spec is None:
            return ResourceAttributeOutcome(status=FetchStatus.NO_FETCH)

        # --- Reduce a sub-resource path to the concrete instance id ---------
        # ``_parse_method_arn`` returns ``resource_id`` as EVERYTHING after the
        # resource type, so a sub-resource route (e.g. POST /pipelines/p-1/execute,
        # GET /pipelines/p-1/executions, POST /pipelines/p-1/dlq/m-9/replay) yields
        # ``resource_id = "p-1/execute"``. The row to authorize against is still the
        # top-level instance (``p-1``); using the raw multi-segment string would
        # build a non-existent key (``PIPELINE#p-1/execute``) and fail-close DENY
        # every legitimate sub-resource request (AC #2 over-DENY hazard). Take the
        # first path segment as the instance id so the fetch targets the real row.
        instance_id = resource_id.split("/", 1)[0]
        if not instance_id:
            # Defensive: a leading slash / empty first segment is not a resolvable
            # instance — nothing concrete to fetch, proceed to AVP as today.
            return ResourceAttributeOutcome(status=FetchStatus.NO_FETCH)
        # A literal collection sub-path (e.g. ``pipelines/executions``) is NOT a
        # concrete instance id — fetching a row keyed by it would miss and
        # fail-close DENY a valid collection route. Skip the fetch; the route's
        # coarse capability already gated it. The universal set covers sub-paths every
        # noun has (``health``); the spec's own set covers type-specific ones.
        if instance_id in spec.collection_literals or instance_id in _UNIVERSAL_COLLECTION_LITERALS:
            return ResourceAttributeOutcome(status=FetchStatus.NO_FETCH)
        resource_id = instance_id

        cache_key = self._attr_cache_key(claim_tenant_id, rtype, resource_id)

        # --- Cache (hot path) — success only ever cached --------------------
        cached = self._l1_get(cache_key)
        if cached is None:
            cached = self._l4_get(cache_key)
            if cached is not None:
                self._l1_set(cache_key, cached)
        if cached is not None:
            return ResourceAttributeOutcome(
                status=FetchStatus.RESOLVED,
                tenant_id=cached.tenant_id,
                owner=cached.owner,
                owner_team=cached.owner_team,
                shared_with_users=list(cached.shared_with_users),
                shared_with_teams=list(cached.shared_with_teams),
            )

        table_name = os.environ.get(spec.table_env_var, "")
        if not table_name:
            # A modelled type whose table env var is missing is a configuration
            # gap on a resource-scoped ABAC decision -> fail closed (never proceed
            # with an unresolved required attribute).
            logger.error(
                "Resource table env var not configured — fail closed",
                extra={"resource_type": rtype, "env_var": spec.table_env_var},
            )
            return ResourceAttributeOutcome(
                status=FetchStatus.DENY_FETCH_ERROR,
                reason=f"resource-table-unconfigured:{spec.table_env_var}",
            )

        key = {
            "PK": spec.pk_template.format(tenant=claim_tenant_id, rid=resource_id),
            "SK": spec.sk_template.format(tenant=claim_tenant_id, rid=resource_id),
        }

        # --- Fetch: breaker-wrapped, timeout-bounded, fail-closed -----------
        try:
            item = self.breaker.call(self._get_item, table_name, key)
        except CircuitBreakerOpenError:
            logger.warning(
                "Resource-attribute fetch breaker OPEN — fail closed",
                extra={"resource_type": rtype, "resource_id": resource_id},
            )
            return ResourceAttributeOutcome(
                status=FetchStatus.DENY_BREAKER_OPEN,
                reason="resource-attribute-fetch-breaker-open",
            )
        except (ReadTimeoutError, ConnectTimeoutError) as e:
            logger.warning(
                "Resource-attribute fetch timed out — fail closed",
                extra={"resource_type": rtype, "resource_id": resource_id, "error": str(e)},
            )
            return ResourceAttributeOutcome(
                status=FetchStatus.DENY_TIMEOUT,
                reason="resource-attribute-fetch-timeout",
            )
        except ClientError as e:
            logger.warning(
                "Resource-attribute fetch client error — fail closed",
                extra={
                    "resource_type": rtype,
                    "resource_id": resource_id,
                    "error_code": e.response.get("Error", {}).get("Code"),
                },
            )
            return ResourceAttributeOutcome(
                status=FetchStatus.DENY_FETCH_ERROR,
                reason="resource-attribute-fetch-error",
            )
        except Exception as e:
            # Any other exception (incl. botocore timeouts surfaced as generic
            # errors) -> fail closed. Never proceed with an unresolved attribute.
            logger.warning(
                "Resource-attribute fetch failed — fail closed",
                extra={"resource_type": rtype, "resource_id": resource_id, "error": str(e)},
            )
            return ResourceAttributeOutcome(
                status=FetchStatus.DENY_FETCH_ERROR,
                reason="resource-attribute-fetch-error",
            )

        # --- Row not found: a required attribute is unresolvable -> DENY -----
        if not item:
            logger.info(
                "Resource row not found — fail closed",
                extra={"resource_type": rtype, "resource_id": resource_id},
            )
            return ResourceAttributeOutcome(
                status=FetchStatus.DENY_NOT_FOUND,
                reason="resource-not-found",
            )

        # --- tenant_id is REQUIRED; missing -> DENY -------------------------
        resolved_tenant = item.get("tenant_id")
        if not isinstance(resolved_tenant, str) or not resolved_tenant.strip():
            logger.warning(
                "Resource row missing required tenant_id — fail closed",
                extra={"resource_type": rtype, "resource_id": resource_id},
            )
            return ResourceAttributeOutcome(
                status=FetchStatus.DENY_MISSING_ATTRIBUTE,
                reason="resource-missing-tenant",
            )

        # --- owner is OPTIONAL (only when the row carries it) ---------------
        owner: str | None = None
        if spec.owner_attribute:
            raw_owner = item.get(spec.owner_attribute)
            if isinstance(raw_owner, str) and raw_owner.strip():
                owner = raw_owner

        # --- OPTIONAL team owner + additive sharing maps ------------------------
        owner_team: str | None = None
        if spec.owner_team_attribute:
            raw_team = item.get(spec.owner_team_attribute)
            if isinstance(raw_team, str) and raw_team.strip():
                owner_team = raw_team

        def _str_list(attr: str | None) -> list[str]:
            if not attr:
                return []
            raw = item.get(attr)
            if not isinstance(raw, (list, set)):
                return []
            return [str(v) for v in raw if isinstance(v, str) and v.strip()]

        shared_users = _str_list(spec.shared_users_attribute)
        shared_teams = _str_list(spec.shared_teams_attribute)

        value = _AttrCacheValue(
            tenant_id=resolved_tenant,
            owner=owner,
            owner_team=owner_team,
            shared_with_users=shared_users,
            shared_with_teams=shared_teams,
        )
        self._l1_set(cache_key, value)
        self._l4_set(cache_key, value)

        return ResourceAttributeOutcome(
            status=FetchStatus.RESOLVED,
            tenant_id=resolved_tenant,
            owner=owner,
            owner_team=owner_team,
            shared_with_users=shared_users,
            shared_with_teams=shared_teams,
        )


# ---------------------------------------------------------------------------
# Declared-entity attribute specs (declared-route authorization).
#
# Keyed by the Cedar entity type name a RouteAuthSpec declares (WITHOUT the
# namespace). Unlike the noun-keyed _FETCH_SPECS above, these are only consulted
# when a route DECLARED its resource — so there is no collection_literals
# denylist: a route with no declaration performs no fetch, explicitly.
#
# Connector / UploadAlias read the Uploads-owned access row
# (PK=TENANT#{t}#UPLOAD_TARGET#{CONNECTOR|ALIAS}#{id}, SK=ALLOWLIST): the
# target's ``uploadAccess`` mode plus the user and team allow-lists the uploads
# service keeps in step with its UPLOAD_GRANT# items.
#
# A target with no row, or a row without a mode, is OPEN: anyone holding the
# uploads:create capability (checked at the edge before Cedar) may upload. An
# admin restricts it to the listed users and teams, or closes it to everyone.
# The key is tenant-in-key, so a cross-tenant id reads as "no row" and resolves
# in the CALLER's tenant; the upload handler's tenant-scoped target lookup
# (alias read / connector_targets.get_connector_for_upload) then 404s it. The
# authorizer never reads the connectors table.
# ---------------------------------------------------------------------------


#: Upload access modes for a Connector / UploadAlias target.
UPLOAD_ACCESS_OPEN = "open"
UPLOAD_ACCESS_RESTRICTED = "restricted"
UPLOAD_ACCESS_CLOSED = "closed"
UPLOAD_ACCESS_MODES = frozenset(
    {UPLOAD_ACCESS_OPEN, UPLOAD_ACCESS_RESTRICTED, UPLOAD_ACCESS_CLOSED}
)


@dataclass(frozen=True)
class EntityAttributeSpec:
    """How to resolve a DECLARED Cedar entity's decision-time attributes.

    Attributes:
        table_env_var: env var holding the backing table name.
        pk_template: ``PK`` format string over ``{tenant}`` and ``{rid}``.
        sk_template: ``SK`` format string over ``{tenant}`` and ``{rid}``.
        upload_allowed_users_attribute: item attribute with the user allow-list.
        upload_allowed_teams_attribute: item attribute with the team allow-list.
    """

    table_env_var: str
    pk_template: str
    sk_template: str
    upload_allowed_users_attribute: str | None = None
    upload_allowed_teams_attribute: str | None = None


_ENTITY_SPECS: dict[str, EntityAttributeSpec] = {
    "Connector": EntityAttributeSpec(
        table_env_var="UPLOAD_ALIASES_TABLE",
        pk_template="TENANT#{tenant}#UPLOAD_TARGET#CONNECTOR#{rid}",
        sk_template="ALLOWLIST",
        upload_allowed_users_attribute="uploadAllowedUsers",
        upload_allowed_teams_attribute="uploadAllowedTeams",
    ),
    "UploadAlias": EntityAttributeSpec(
        table_env_var="UPLOAD_ALIASES_TABLE",
        pk_template="TENANT#{tenant}#UPLOAD_TARGET#ALIAS#{rid}",
        sk_template="ALLOWLIST",
        upload_allowed_users_attribute="uploadAllowedUsers",
        upload_allowed_teams_attribute="uploadAllowedTeams",
    ),
}


def _resolve_entity_impl(
    resolver: ResourceAttributeResolver,
    entity_type: str,
    resource_id: str,
    claim_tenant_id: str,
) -> ResourceAttributeOutcome:
    """Resolve a DECLARED entity's attributes — bounded, cached, fail-closed.

    Same machinery as ``resolve()`` (breaker + timeout + L1/L4 cache + strict
    fail-closed statuses), but keyed by the declared Cedar entity type instead of
    a route noun, and with NO literal-vs-id guessing: the caller (the route
    table) already bound the instance id.
    """
    spec = _ENTITY_SPECS.get(entity_type)
    if spec is None:
        # Declared entity with no attribute spec — nothing to fetch; AVP decides
        # on the entity identity + policies alone.
        return ResourceAttributeOutcome(status=FetchStatus.NO_FETCH)
    if not resource_id or resource_id == "*":
        return ResourceAttributeOutcome(status=FetchStatus.NO_FETCH)

    cache_key = resolver._attr_cache_key(claim_tenant_id, f"entity:{entity_type}", resource_id)
    cached = resolver._l1_get(cache_key)
    if cached is None:
        cached = resolver._l4_get(cache_key)
        if cached is not None:
            resolver._l1_set(cache_key, cached)
    if cached is not None:
        return ResourceAttributeOutcome(
            status=FetchStatus.RESOLVED,
            tenant_id=cached.tenant_id,
            upload_access=cached.upload_access or UPLOAD_ACCESS_OPEN,
            upload_allowed_users=list(cached.shared_with_users),
            upload_allowed_teams=list(cached.shared_with_teams),
        )

    table_name = os.environ.get(spec.table_env_var, "")
    if not table_name:
        logger.error(
            "Declared-entity table env var not configured — fail closed",
            extra={"entity_type": entity_type, "env_var": spec.table_env_var},
        )
        return ResourceAttributeOutcome(
            status=FetchStatus.DENY_FETCH_ERROR,
            reason=f"entity-table-unconfigured:{spec.table_env_var}",
        )

    key = {
        "PK": spec.pk_template.format(tenant=claim_tenant_id, rid=resource_id),
        "SK": spec.sk_template.format(tenant=claim_tenant_id, rid=resource_id),
    }
    try:
        item = resolver.breaker.call(resolver._get_item, table_name, key)
    except CircuitBreakerOpenError:
        return ResourceAttributeOutcome(
            status=FetchStatus.DENY_BREAKER_OPEN,
            reason="entity-attribute-fetch-breaker-open",
        )
    except (ReadTimeoutError, ConnectTimeoutError):
        return ResourceAttributeOutcome(
            status=FetchStatus.DENY_TIMEOUT,
            reason="entity-attribute-fetch-timeout",
        )
    except Exception as e:  # noqa: BLE001 — every failure mode fails closed
        logger.warning(
            "Declared-entity attribute fetch failed — fail closed",
            extra={"entity_type": entity_type, "resource_id": resource_id, "error": str(e)},
        )
        return ResourceAttributeOutcome(
            status=FetchStatus.DENY_FETCH_ERROR,
            reason="entity-attribute-fetch-error",
        )

    if not item:
        # No access row: the target is open (the default). Resolved in the
        # caller's tenant; see the module comment above for the cross-tenant case.
        value = _AttrCacheValue(
            tenant_id=claim_tenant_id, owner=None, upload_access=UPLOAD_ACCESS_OPEN
        )
        resolver._l1_set(cache_key, value)
        resolver._l4_set(cache_key, value)
        return ResourceAttributeOutcome(
            status=FetchStatus.RESOLVED,
            tenant_id=claim_tenant_id,
            upload_access=UPLOAD_ACCESS_OPEN,
        )

    resolved_tenant = item.get("tenantId") or item.get("tenant_id")
    if not isinstance(resolved_tenant, str) or not resolved_tenant.strip():
        return ResourceAttributeOutcome(
            status=FetchStatus.DENY_MISSING_ATTRIBUTE,
            reason="upload-target-missing-tenant",
        )

    def _str_list(attr: str | None) -> list[str]:
        if not attr:
            return []
        raw = item.get(attr)
        if not isinstance(raw, (list, set)):
            return []
        return [str(v) for v in raw if isinstance(v, str) and v.strip()]

    allowed_users = _str_list(spec.upload_allowed_users_attribute)
    allowed_teams = _str_list(spec.upload_allowed_teams_attribute)
    access = item.get("uploadAccess") or UPLOAD_ACCESS_OPEN
    if access not in UPLOAD_ACCESS_MODES:
        # An unknown mode is a corrupt row, not a reason to open the target.
        return ResourceAttributeOutcome(
            status=FetchStatus.DENY_MISSING_ATTRIBUTE,
            reason="upload-target-unknown-access-mode",
        )

    value = _AttrCacheValue(
        tenant_id=resolved_tenant,
        owner=None,
        shared_with_users=allowed_users,
        shared_with_teams=allowed_teams,
        upload_access=access,
    )
    resolver._l1_set(cache_key, value)
    resolver._l4_set(cache_key, value)

    return ResourceAttributeOutcome(
        status=FetchStatus.RESOLVED,
        tenant_id=resolved_tenant,
        upload_access=access,
        upload_allowed_users=allowed_users,
        upload_allowed_teams=allowed_teams,
    )


# Module-scope singleton — L1 cache + breaker state persist across warm invokes.
RESOLVER = ResourceAttributeResolver()


def resolve_declared_entity(
    entity_type: str,
    resource_id: str,
    claim_tenant_id: str,
) -> ResourceAttributeOutcome:
    """Resolve a DECLARED route's Cedar entity attributes via the shared resolver.

    Public entrypoint for the declared-route path in ``handler.py``. Uses the
    module singleton so the L1 cache and circuit breaker are shared with the
    legacy noun-keyed ``RESOLVER.resolve`` path.
    """
    return _resolve_entity_impl(RESOLVER, entity_type, resource_id, claim_tenant_id)
