"""Pre-Token-Generation V2 Lambda handler for adding custom claims to Cognito tokens.

This Lambda is triggered before token generation (V2_0 trigger) and adds custom
claims to the Cognito tokens:
- custom:tenant_id — the user's active tenant from DynamoDB (BOTH tokens)
- custom:teams — comma-separated, sorted ids of the user's active teams in the
  active tenant, from Teams' per-member row (ACCESS TOKEN ONLY)
- custom:permissions — normalized, comma-separated union of the member's role
  set, their teams' sets and their direct grants in the active tenant (ACCESS
  TOKEN ONLY)

Cognito groups are not an input: they are shared by every tenant.

The V2 response uses ``claimsAndScopeOverrideDetails`` with separate
``accessTokenGeneration`` and ``idTokenGeneration`` sections. **Permissions are
emitted only into the access token** — authorization (the API Gateway custom
authorizer and the frontend's CASL layer) reads scopes from the access token, so
the ID token carries identity context (incl. ``custom:tenant_id``) only.

Permissions are **normalized** via ``shared_utilities.permissions.normalize_scopes``
before encoding: redundant scopes are collapsed under wildcards (``assets:read``
drops when ``assets:*`` or ``*:read`` is present; a full tenant grant collapses to
``*:*``). This keeps ``custom:permissions`` well under the Cognito attribute byte
limit for any sane permission set and removes the previous hard-fail-on-oversize
behavior.

## Reads — two round trips, because sign-in waits on them

Every sign-in and every token refresh blocks on this Lambda inside Cognito's
``RespondToAuthChallenge``. Measured on a test deployment it was cold on almost every
sign-in (~1.1 s Init + ~0.9 s handler) and made four DynamoDB round trips one
after another, building a fresh ``boto3`` client for two of them. Now:

1. **The active tenant** — ``GetItem`` on the Users table
   (``PK=USER#{sub}``, ``SK=ACTIVE_TENANT``), or, when there is no pointer, the
   sole-membership ``Query``. Everything below is keyed by its answer.
2. **One ``BatchGetItem`` across two tables** for everything that depends only
   on that tenant: its CONFIG ``status`` (Tenants/config table) and the user's
   and every team's ``RESOLVED_PERMISSIONS`` (Permissions table,
   ``PK=TENANT#{t}#USER#{sub}`` and ``PK=TENANT#{t}#TEAM#{team}``).

Grants are fetched even for a suspended tenant and then discarded: the claims are
exactly what the previous sequential reads produced, one round trip sooner. A read
fault still fails token issuance (fail-closed) — the batch raises like the single
reads did.

One low-level client serves every read and lives for the container. The
``boto3.resource`` layer is gone: it was built only to wrap the same calls.
"""

import os
import time
from dataclasses import dataclass
from typing import Any

import boto3
from aws_lambda_powertools import Logger

try:
    from shared_utilities.permissions import normalize_scopes
except ImportError:  # pragma: no cover - resilience against shared-layer version skew

    def normalize_scopes(scopes):
        """Fallback when the shared layer predates ``normalize_scopes``.

        De-dups and sorts without wildcard collapse. Never lets a layer version
        skew break token issuance; the byte-budget truncation still applies.
        """
        return sorted({s for s in scopes if s and ":" in s})


logger = Logger()

#: The one DynamoDB client, created on first use and kept for the container.
_dynamodb_client = None

# Maximum encoded permissions size in bytes (Cognito custom attribute limit)
_MAX_PERMISSIONS_BYTES = 2048

#: DynamoDB's per-request key limit for BatchGetItem, across all tables.
_BATCH_GET_MAX_KEYS = 100

_SK_ACTIVE_TENANT = "ACTIVE_TENANT"
_SK_TENANT_CONFIG = "CONFIG"
_SK_RESOLVED = "RESOLVED_PERMISSIONS"
_SK_MEMBERSHIP_PREFIX = "MEMBERSHIP#TENANT#"
#: Teams' per-member projection: ``PK=TENANT#{t}#USER#{sub}``, ``SK=TEAMS``.
_SK_USER_TEAMS = "TEAMS"

#: Roles that grant a system permission set. Role ``none`` grants nothing.
#: Kept in step with ``shared_utilities.system_permission_sets.ROLE_PERMISSION_SETS``
#: (pre-token is a standalone Lambda; a guardrail test pins the two together).
_ROLES_WITH_SETS: tuple[str, ...] = ("viewer", "editor", "admin")


def _role_pk(tenant_id: str, role: str) -> str:
    return f"TENANT#{tenant_id}#ROLE#{role}"


_TENANT_CLAIM = "custom:tenant_id"


def _client() -> Any:
    """The container's DynamoDB client (lazy)."""
    global _dynamodb_client
    if _dynamodb_client is None:
        _dynamodb_client = boto3.client("dynamodb")
    return _dynamodb_client


def _table_name(env_var: str) -> str:
    return os.environ.get(env_var, "").strip()


def _string(item: dict[str, Any], *names: str) -> str | None:
    """The first non-empty string attribute of a low-level (typed) DynamoDB item."""
    for name in names:
        value = (item.get(name) or {}).get("S")
        if value:
            return value
    return None


@dataclass(frozen=True)
class TenantGrants:
    """What the one batch read found for a tenant."""

    suspended: bool
    scopes: frozenset[str]
    #: The user's active team ids in THIS tenant (Teams' projection row).
    teams: tuple[str, ...] = ()
    #: False when the batch was asked to confirm the membership row and it was
    #: absent: the ACTIVE_TENANT pointer is stale and must not be honoured.
    member: bool = True


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Handle Pre-Token-Generation V2_0 trigger from Cognito.

    Args:
        event: Cognito V2_0 trigger event containing user attributes and groups
        _context: Lambda context (unused)

    Returns:
        Modified event with custom claims added to both access and ID tokens
    """
    user_sub = event.get("request", {}).get("userAttributes", {}).get("sub", "")
    user_email = event.get("request", {}).get("userAttributes", {}).get("email", "")

    # Read 1: GetItem for active tenant
    active_tenant = _get_active_tenant(user_sub)
    # The pointer is a preference, not proof of membership. The batch below
    # always re-reads the membership row (status and role).

    # Auto-bind fallback: an explicit ACTIVE_TENANT pointer
    # always wins. When there is none, a user who belongs to *exactly one* tenant
    # is auto-bound to that sole existing membership for this token — closing the
    # gap where an invited single-tenant user (a MEMBERSHIP#TENANT# record with no
    # pointer) would otherwise be stranded in the lobby. This binds a membership
    # the user already has; it never fabricates ``default``. A user with
    # zero memberships, or two-or-more memberships and no pointer, resolves to
    # None → no claims → lobby / tenant-picker (the pre-token path must not guess
    # which tenant is active for a multi-tenant user). Resolved in-memory only —
    # no ACTIVE_TENANT record is written (keeps the Lambda read-only).
    if not active_tenant:
        active_tenant = _get_sole_membership(user_sub)

    # Identity context (custom:tenant_id) goes in BOTH tokens; permissions go in
    # the ACCESS token only (authorization reads scopes from the access token).
    access_claims: dict[str, str] = {}
    id_claims: dict[str, str] = {}

    # Human-readable actor identity for downstream attribution. Access tokens
    # carry no ``email`` claim by default, yet the whole downstream chain is
    # already plumbed for it (JWT strategy reads ``claims.email`` → authorizer
    # context ``email`` → middleware ``ctx.email``) and stayed empty forever —
    # so audit/history surfaces could only show raw user subs. Additive,
    # informational-only: nothing branches authorization on it.
    if user_email:
        access_claims["email"] = user_email
    # The person's display name, for the same attribution chain (authorizer context
    # ``displayName`` → activity actor labels). Informational only, like ``email``.
    display_name = _display_name(event.get("request", {}).get("userAttributes", {}))
    if display_name:
        access_claims["name"] = display_name

    if active_tenant:
        access_claims["custom:tenant_id"] = active_tenant
        id_claims["custom:tenant_id"] = active_tenant

        # Read 2: ONE BatchGetItem — the tenant's status and every grant row.
        #
        # Suspension propagation. If the tenant is NOT active
        # (suspended / inactive), ALL permissions are withheld: the identity claim
        # (custom:tenant_id) is still emitted so the token is well-formed and routes
        # to the tenant, but with no custom:permissions the user holds zero scopes
        # and every action in the suspended tenant is denied fail-closed on their
        # next token refresh (bounded window). Enforced here at mint time — the same
        # place grants are resolved — so no separate revocation path is needed.
        #
        # The union covers the user's DIRECT (principal-scoped) permissions and
        # their TEAM (Cognito-group) permissions. A set assigned
        # directly to the user must reach ``custom:permissions`` even when the user
        # belongs to no team. Both sources are unioned raw and normalized ONCE, so a
        # cross-source union can newly satisfy a wildcard.
        grants = _read_tenant_grants(active_tenant, user_sub)

        if not grants.member:
            # Stale pointer: the user was removed from that tenant. Resolve as if
            # there were no pointer. This costs extra reads only on this path.
            logger.warning(
                "ACTIVE_TENANT names a tenant the user is no longer a member of; ignoring it",
                extra={"user_sub": user_sub, "active_tenant": active_tenant},
            )
            access_claims.pop("custom:tenant_id", None)
            id_claims.pop("custom:tenant_id", None)
            active_tenant = _get_sole_membership(user_sub)
            if active_tenant:
                access_claims["custom:tenant_id"] = active_tenant
                id_claims["custom:tenant_id"] = active_tenant
                grants = _read_tenant_grants(active_tenant, user_sub)

        if not active_tenant:
            # Stale pointer and no single membership to fall back to: lobby or
            # tenant picker, exactly as if the pointer had never existed.
            pass
        elif grants.suspended:
            logger.info(
                "Active tenant is suspended/inactive — emitting identity claim only, "
                "no permissions (suspension propagation)",
                extra={"user_sub": user_sub, "active_tenant": active_tenant},
            )
        else:
            if grants.teams:
                # custom:teams — this tenant's team ids only, ACCESS TOKEN ONLY,
                # sorted. Same source as the team permissions (Teams' projection
                # row), so the two claims stay coherent. Byte-guarded fail-closed.
                access_claims["custom:teams"] = _encode_teams(list(grants.teams))
            if grants.scopes:
                access_claims["custom:permissions"] = _encode_scopes(set(grants.scopes))

    logger.info(
        "Adding claims to token",
        extra={
            "user_sub": user_sub,
            "active_tenant": active_tenant,
            "team_count": len(grants.teams) if active_tenant else 0,
            "has_teams": "custom:teams" in access_claims,
            "has_permissions": "custom:permissions" in access_claims,
        },
    )

    # Set the V2 claims override in the response.
    # Permissions are intentionally absent from idTokenGeneration.
    event["response"] = {
        "claimsAndScopeOverrideDetails": {
            "accessTokenGeneration": {
                "claimsToAddOrOverride": access_claims,
                "claimsToSuppress": [],
                "scopesToAdd": [],
                "scopesToSuppress": [],
            },
            "idTokenGeneration": {
                "claimsToAddOrOverride": id_claims,
                # Cognito copies readable user attributes into the ID token,
                # including the static custom:tenant_id written at creation. When
                # this trigger resolves no tenant (removed member, stale pointer,
                # multi-tenant user without a pointer) that leftover value would
                # tell the SPA the user is active in a tenant the access token
                # does not grant. Suppress it so both tokens agree.
                "claimsToSuppress": [] if "custom:tenant_id" in id_claims else [_TENANT_CLAIM],
            },
            "groupOverrideDetails": {
                "groupsToOverride": None,
                "iamRolesToOverride": None,
                "preferredRole": None,
            },
        }
    }

    return event


def _display_name(attributes: dict[str, Any]) -> str:
    """``given_name family_name`` from the Cognito user, else its ``name``; "" when neither."""
    given = str(attributes.get("given_name") or "").strip()
    family = str(attributes.get("family_name") or "").strip()
    full = " ".join(part for part in (given, family) if part)
    return full or str(attributes.get("name") or "").strip()


def _encode_teams(team_groups: list[str]) -> str:
    """Encode the user's team names into the ``custom:teams`` claim value.

    Comma-separated, sorted for determinism, and byte-capped fail-closed via the
    same guard as permissions: if a pathological team list exceeds the Cognito
    attribute limit, whole names are dropped (never split) rather than raising.
    """
    names = sorted({t for t in team_groups if t})
    encoded = ",".join(names)
    if len(encoded.encode("utf-8")) > _MAX_PERMISSIONS_BYTES:
        logger.warning(
            "Teams exceed byte limit; truncating (fail-closed)",
            extra={"team_count": len(names), "byte_count": len(encoded.encode("utf-8"))},
        )
        encoded = _truncate_scopes_to_bytes(names, _MAX_PERMISSIONS_BYTES)
    return encoded


def _read_tenant_grants(tenant_id: str, user_sub: str) -> TenantGrants:
    """The tenant's status and the user's granted scopes and teams.

    Read 1, one BatchGetItem (only for the tables that are configured):

    * Tenants/config table: ``PK=TENANT#{t}``, ``SK=CONFIG`` (``status``).
    * Users table: ``PK=USER#{sub}``, ``SK=MEMBERSHIP#TENANT#{t}`` (``status``,
      ``role``). Only an active membership grants; its role adds the role's set.
    * Permissions table: the user's direct row ``PK=TENANT#{t}#USER#{sub}`` and
      the tenant's role rows ``PK=TENANT#{t}#ROLE#{role}``, ``SK=RESOLVED_PERMISSIONS``.
    * Teams table: ``PK=TENANT#{t}#USER#{sub}``, ``SK=TEAMS`` (``team_ids``), the
      user's active teams in this tenant.

    Read 2, only when the user has teams: one BatchGetItem for each team's
    ``PK=TENANT#{t}#TEAM#{id}``, ``SK=RESOLVED_PERMISSIONS``.

    Teams come from Teams' rows for this tenant only, never from Cognito groups,
    which are shared across tenants. Only an ``active`` CONFIG row grants:
    ``suspended``/``inactive`` revoke, and so does a missing CONFIG row, which is
    what a deleted tenant leaves behind. A read fault raises (fail-closed), so
    Cognito fails token issuance rather than minting a token whose suspension
    state or grants are unknown.
    """
    tenants_table = _table_name("TENANTS_TABLE_NAME")
    permissions_table = _table_name("PERMISSIONS_TABLE_NAME")
    users_table = _table_name("USERS_TABLE_NAME") if user_sub else None
    teams_table = _table_name("TEAMS_TABLE_NAME") if user_sub else None
    membership_sk = f"{_SK_MEMBERSHIP_PREFIX}{tenant_id}"
    user_pk = f"TENANT#{tenant_id}#USER#{user_sub}"
    role_pks = {_role_pk(tenant_id, r): r for r in _ROLES_WITH_SETS}

    requests: dict[str, dict[str, Any]] = {}

    def want(table: str, pk: str, sk: str, *attributes: str) -> None:
        entry = requests.setdefault(table, {"keys": [], "attributes": {"PK", "SK"}})
        entry["keys"].append({"PK": {"S": pk}, "SK": {"S": sk}})
        entry["attributes"].update(attributes)

    if tenants_table:
        want(tenants_table, f"TENANT#{tenant_id}", _SK_TENANT_CONFIG, "status")
    if users_table:
        want(users_table, f"USER#{user_sub}", membership_sk, "status", "role")
    if permissions_table:
        if user_sub:
            want(permissions_table, user_pk, _SK_RESOLVED, "permissions")
        if users_table:
            # Every role row rides in this batch, since the member's role is only
            # known once the membership row comes back; the one matching it is used.
            for pk in role_pks:
                want(permissions_table, pk, _SK_RESOLVED, "permissions")
    if teams_table:
        want(teams_table, user_pk, _SK_USER_TEAMS, "team_ids")

    if not requests:
        return TenantGrants(suspended=False, scopes=frozenset())

    rows = _fail_closed_batch(requests, tenant_id)

    config_found = False
    suspended = False
    # Without a users table there is no membership to check (and no role).
    member = not users_table
    role: str | None = None
    role_scopes: dict[str, set[str]] = {}
    teams: set[str] = set()
    scopes: set[str] = set()
    for table, items in rows.items():
        for item in items:
            pk = _string(item, "PK") or ""
            sk = _string(item, "SK")
            if table == tenants_table and sk == _SK_TENANT_CONFIG:
                config_found = True
                suspended = _string(item, "status") in ("suspended", "inactive")
            elif table == users_table and sk == membership_sk:
                # Only an ACTIVE membership counts: suspended, invited and
                # removing members get no tenant claims. No status = active.
                member = _string(item, "status") in (None, "active")
                role = _string(item, "role")
            elif table == teams_table and sk == _SK_USER_TEAMS and pk == user_pk:
                teams = {t for t in (item.get("team_ids") or {}).get("SS", []) if t}
            elif table == permissions_table and sk == _SK_RESOLVED:
                if pk in role_pks:
                    role_scopes[role_pks[pk]] = _permission_scopes(item)
                else:
                    scopes |= _permission_scopes(item)
    if member and role:
        # The role is the baseline; role "none" (or an unknown role) adds nothing.
        scopes |= role_scopes.get(role, set())
    if tenants_table and not config_found:
        logger.warning(
            "Tenant has no CONFIG row (deleted or never provisioned); withholding grants",
            extra={"tenant_id": tenant_id},
        )
        suspended = True
    # A suspended tenant grants nothing, so its teams' rows are not read.
    if member and teams and permissions_table and not suspended:
        team_rows = _fail_closed_batch(
            {
                permissions_table: {
                    "keys": [
                        {"PK": {"S": f"TENANT#{tenant_id}#TEAM#{t}"}, "SK": {"S": _SK_RESOLVED}}
                        for t in sorted(teams)
                    ],
                    "attributes": {"SK", "permissions"},
                }
            },
            tenant_id,
        )
        for item in team_rows.get(permissions_table, []):
            if _string(item, "SK") == _SK_RESOLVED:
                scopes |= _permission_scopes(item)
    return TenantGrants(
        suspended=suspended,
        scopes=frozenset(scopes),
        member=member,
        teams=tuple(sorted(teams)) if member else (),
    )


def _fail_closed_batch(requests: dict[str, dict[str, Any]], tenant_id: str) -> dict[str, list]:
    try:
        return _batch_get(requests)
    except Exception as e:
        logger.error(
            "Failed to read tenant status and grants from DynamoDB (fail-closed)",
            extra={"tenant_id": tenant_id, "error": str(e)},
        )
        raise


def _permission_scopes(item: dict[str, Any]) -> set[str]:
    """The scope strings of one RESOLVED_PERMISSIONS row.

    Permit-only: ``permissions`` is stored as a List of Strings (``L`` of ``S``), and
    only those string leaves are read. There is no per-scope effect to honour, so any
    other shape in the list — a boolean included — contributes nothing.
    """
    perms_attr = item.get("permissions", {})
    scopes: set[str] = set()
    if "L" in perms_attr:
        for p in perms_attr["L"]:
            if "S" in p:
                scopes.add(p["S"])
    return scopes


def _batch_get(requests: dict[str, dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Run a multi-table BatchGetItem, 100 keys per call, retrying unprocessed keys.

    ``requests`` maps a table name to its ``keys`` and the ``attributes`` to project.
    Returns the rows found, by table. Missing items are simply absent.
    """
    client = _client()
    flat = [(table, key) for table, entry in requests.items() for key in entry["keys"]]
    found: dict[str, list[dict[str, Any]]] = {}

    for start in range(0, len(flat), _BATCH_GET_MAX_KEYS):
        chunk = flat[start : start + _BATCH_GET_MAX_KEYS]
        request_items: dict[str, Any] = {}
        for table, key in chunk:
            attributes = sorted(requests[table]["attributes"])
            spec = request_items.setdefault(
                table,
                {
                    "Keys": [],
                    "ProjectionExpression": ", ".join(f"#a{i}" for i in range(len(attributes))),
                    "ExpressionAttributeNames": {f"#a{i}": a for i, a in enumerate(attributes)},
                    # A token minted from a stale read keeps a revoked grant or a
                    # removed membership for its whole lifetime.
                    "ConsistentRead": True,
                },
            )
            spec["Keys"].append(key)

        attempt = 0
        while request_items:
            response = client.batch_get_item(RequestItems=request_items)
            for table, items in response.get("Responses", {}).items():
                found.setdefault(table, []).extend(items)
            request_items = response.get("UnprocessedKeys") or {}
            if request_items:
                # Throttled keys: back off briefly before asking again. Cognito's
                # 5-second trigger deadline bounds this loop.
                attempt += 1
                time.sleep(min(0.05 * (2**attempt), 0.4))
    return found


def _encode_scopes(scopes: set[str]) -> str:
    """Normalize a scope set and encode it for the ``custom:permissions`` claim.

    Collapses redundant scopes under wildcards (lossless), joins comma-separated,
    and applies the fail-closed byte-budget truncation. Shared by the user+team
    union path so the final claim is normalized exactly once.
    """
    normalized = normalize_scopes(scopes)
    encoded = ",".join(normalized)

    byte_count = len(encoded.encode("utf-8"))
    if byte_count > _MAX_PERMISSIONS_BYTES:
        logger.warning(
            "Normalized permissions exceed byte limit; truncating (fail-closed)",
            extra={"scope_count": len(normalized), "byte_count": byte_count},
        )
        encoded = _truncate_scopes_to_bytes(normalized, _MAX_PERMISSIONS_BYTES)

    return encoded


def _truncate_scopes_to_bytes(scopes: list[str], max_bytes: int) -> str:
    """Join scopes into a comma-separated string that fits within ``max_bytes``.

    Adds whole scopes in order until the next one would exceed the limit, so the
    result never over-grants and never splits a scope string. Fail-closed: fewer
    scopes than requested, never more.
    """
    out: list[str] = []
    total = 0
    for scope in scopes:
        extra = len(scope.encode("utf-8")) + (1 if out else 0)
        if total + extra > max_bytes:
            break
        out.append(scope)
        total += extra
    return ",".join(out)


def _get_active_tenant(user_sub: str) -> str | None:
    """Read the user's active tenant from DynamoDB.

    Fail-closed semantics (AC #3):
    - **Legitimate absence** — the read succeeds but no ``ACTIVE_TENANT`` item
      exists: the user is genuinely tenant-less (lobby state). Return ``None``
      and emit no claims; the edge authorizer rejects a token missing
      ``custom:tenant_id`` and routes the user to the no-tenant lobby. This is
      NOT a failure and must NOT raise. No ``default`` tenant is fabricated.
    - **Unexpected error** — the DynamoDB read itself faults (throttle, misconfig
      for a user who has data): re-raise so ``handler()`` propagates and Cognito
      fails token issuance (no token without a valid claim set).

    Args:
        user_sub: User's Cognito sub (UUID)

    Returns:
        Active tenant ID, or None when the user has no active-tenant record.
    """
    table = _table_name("USERS_TABLE_NAME")
    if not table or not user_sub:
        return None

    try:
        response = _client().get_item(
            TableName=table,
            Key={"PK": {"S": f"USER#{user_sub}"}, "SK": {"S": _SK_ACTIVE_TENANT}},
            # Project both the snake_case attribute the repos write
            # (MeRepository.set_active_tenant → `tenant_id`) and the legacy
            # camelCase name, so the read is agnostic to the seed convention.
            ProjectionExpression="tenant_id, tenantId",
            # A user who just switched tenants signs in again straight away.
            ConsistentRead=True,
        )
    except Exception as e:
        # Infrastructure/read fault — fail closed by propagating so Cognito does
        # not mint a token with an incomplete claim set.
        logger.error(
            "Failed to read active tenant from DynamoDB (fail-closed)",
            extra={"user_sub": user_sub, "error": str(e)},
        )
        raise

    # Read succeeded, no item — legitimate tenant-less/lobby state.
    # Prefer the snake_case attribute (repo + bootstrap-seed convention);
    # tolerate a legacy camelCase `tenantId` for backward compatibility.
    return _string(response.get("Item") or {}, "tenant_id", "tenantId")


def _get_sole_membership(user_sub: str) -> str | None:
    """Resolve the user's tenant when they have exactly one membership (AC #2/#3).

    Called only when there is no explicit ``ACTIVE_TENANT`` pointer. Queries the
    user's tenant memberships with the same access pattern
    ``MeRepository.get_user_memberships`` uses — ``PK = USER#{sub}`` +
    ``SK begins_with MEMBERSHIP#TENANT#`` — and returns the sole membership's
    tenant id **only** when the user belongs to exactly one tenant.

    - **Exactly one** membership → return that tenant id (auto-bind, AC #2).
    - **Zero** memberships → ``None`` (lobby). Never fabricates ``default``.
    - **Two or more** memberships → ``None`` (tenant-picker). The pre-token path
      must not guess which tenant is active for a multi-tenant user (AC #3).

    Only ACTIVE memberships count; the read stops as soon as a second active
    one is found.

    Fail-closed semantics (mirrors ``_get_active_tenant``):
    - **Unexpected read fault** → re-raise so ``handler()`` propagates and Cognito
      fails token issuance (no token with an incomplete claim set).
    - **Legitimate absence** (empty result) → ``None``, emit no claims, no raise.

    Args:
        user_sub: User's Cognito sub (UUID).

    Returns:
        The sole membership's tenant id, or ``None`` when the user has zero or
        multiple memberships.
    """
    table = _table_name("USERS_TABLE_NAME")
    if not table or not user_sub:
        return None

    # Every membership row is read (a person has a handful), because only ACTIVE
    # ones count: a user with one active and one suspended membership is bound
    # to the active one. Limit + FilterExpression cannot express "exactly one",
    # since DynamoDB applies Limit before the filter.
    params: dict[str, Any] = {
        "TableName": table,
        "KeyConditionExpression": "PK = :pk AND begins_with(SK, :sk)",
        "ExpressionAttributeValues": {
            ":pk": {"S": f"USER#{user_sub}"},
            ":sk": {"S": _SK_MEMBERSHIP_PREFIX},
        },
        "ProjectionExpression": "SK, #st",
        "ExpressionAttributeNames": {"#st": "status"},
        "ConsistentRead": True,
    }
    active: list[str] = []
    try:
        while True:
            response = _client().query(**params)
            for item in response.get("Items", []):
                if _string(item, "status") in (None, "active"):
                    active.append((_string(item, "SK") or "")[len(_SK_MEMBERSHIP_PREFIX) :])
                    if len(active) > 1:
                        # Two or more active → tenant picker; no need to read on.
                        return None
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            params["ExclusiveStartKey"] = last_key
    except Exception as e:
        # Infrastructure/read fault — fail closed by propagating so Cognito does
        # not mint a token with an incomplete claim set.
        logger.error(
            "Failed to query memberships from DynamoDB (fail-closed)",
            extra={"user_sub": user_sub, "error": str(e)},
        )
        raise

    # Zero active → lobby; exactly one → auto-bind to it.
    return active[0] if active else None
