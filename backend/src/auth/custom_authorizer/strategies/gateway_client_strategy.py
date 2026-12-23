"""Gateway delegated calls.

A gateway's Media Lake target calls the API with the OAuth token AgentCore
Identity attached for the gateway's own Cognito app client. This strategy:

1. verifies the token as the JWT strategy does (signature, issuer, expiry),
   and requires an access token of a known gateway client;
2. binds the call to the run ``X-ML-Run-Id`` names (a value only the
   interceptor sets) with one lookup: a miss is index lag, so it is a
   dependency error that API Gateway answers 503 with Retry-After; a
   run that is closed, expired or keyed under another tenant is 401;
3. takes the tenant, actor, cap and team snapshot from the run, never from a
   header;
4. resolves the actor's permissions live (the tenant's status and
   the RESOLVED_PERMISSIONS rows of the user and the snapshot teams), from
   DynamoDB only, and intersects them with the gateway ceiling and the cap.

The principal is a service principal named after the gateway client, acting on
behalf of the run's user (none for a pipeline actor), with ``run_id`` and
``acting_service`` in its metadata.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger

from models import AuthStrategy, InvalidTokenError, Principal, PrincipalType
from strategies.base import BaseAuthStrategy

logger = Logger(child=True)

#: Both gateways' ceiling (the 12 core scopes, six collection, two comment, four
#: prompt, two run-troubleshooting, template list and read, review-type reads, and
#: pipeline delete).
GATEWAY_CEILING: frozenset[str] = frozenset(
    {
        "search:read",
        "assets:read",
        "assets:update",
        # save_generated_media (POST /models/jobs/{jobId}/save):
        # keeps a generation as a library asset. Intersected with the user's own
        # permissions, and approval-gated as a write.
        "assets:create",
        "pipelines:list",
        "pipelines:read",
        "entities:list",
        "entities:read",
        "nodes:read",
        "models:read",
        "models:invoke",
        "agents:invoke",
        # Collection tools: list, read, create, and add or remove items.
        # Intersected with the user's own permissions; the writes are
        # approval-gated.
        "collections:list",
        "collections:read",
        "collections:create",
        "collections.items:list",
        "collections.items:add",
        "collections.items:remove",
        # list_comments and add_comment; add_comment is a write.
        "assets.comments:read",
        "assets.comments:write",
        # Prompt tools for building pipelines: list/get/validate a prompt, and create,
        # edit and publish one. Intersected with the user's own permissions; the
        # writes are approval-gated.
        "prompts:read",
        "prompts:create",
        "prompts:update",
        "prompts:publish",
        # ``use_prompt``: compile a prompt for Apply and record the
        # applied execution. Intersected with the user's own permissions; a Run goes
        # through ``models:invoke`` above and is approval-gated.
        "prompts:execute",
        # Troubleshooting a pipeline run: read executions and their steps
        # (pipelines.executions:list) and the steps' own log lines
        # (pipelines:read_logs). Read-only, and intersected with the user's own
        # permissions, so a user who cannot read logs in the app cannot read them
        # through the assistant either.
        "pipelines.executions:list",
        "pipelines:read_logs",
        # Building pipelines from proven parts: search the shipped pipeline templates
        # (templates:list; the catalog listing handlers check it even though the
        # route table maps GET /templates/resources to templates:read), read one
        # (templates:read), and read the review types a human-review step needs
        # (reviews:read). Read-only, intersected with the user's own permissions.
        "templates:list",
        "templates:read",
        "reviews:read",
        # delete_pipeline: approval-gated (always), and intersected with the user's
        # own permissions, so only a user who may delete a pipeline can.
        "pipelines:delete",
    }
)
#: A run that has not ended (statuses); terminal ones are 401.
OPEN_STATUSES = frozenset(
    {"starting", "running", "awaiting-input", "awaiting-approval", "awaiting-authorization"}
)
RUN_ID_HEADER = "x-ml-run-id"
RUN_INDEX_NAME = "GSI3"
_NO_PERMISSION_STATUSES = frozenset({"suspended", "inactive"})


class DependencyError(Exception):
    """A dependency fault or a lookup miss: never a caller fault.

    The handler lets it escape, so API Gateway answers AUTHORIZER_FAILURE,
    which the API's gateway responses remap to 503 with Retry-After.
    """


# ------------------------------------------- permission resolution (self-contained copy)


def resolve_effective_access(
    *,
    tenant_id: str,
    user_id: str | None,
    teams: Iterable[str],
    read: Callable,
    role: str | None = None,
) -> list[str]:
    """access_resolver; parity with shared_utilities.access.resolve_effective_access.

    ``role`` is the user's active membership role, which is the baseline
    permission set, so its ROLE row joins the union.
    """
    teams = list(teams)
    config_key = (f"TENANT#{tenant_id}", "CONFIG")
    sources: list[tuple[str, str]] = []
    if user_id:
        sources.append((f"TENANT#{tenant_id}#USER#{user_id}", "RESOLVED_PERMISSIONS"))
    if user_id and role:
        sources.append((f"TENANT#{tenant_id}#ROLE#{role}", "RESOLVED_PERMISSIONS"))
    sources.extend((f"TENANT#{tenant_id}#TEAM#{team}", "RESOLVED_PERMISSIONS") for team in teams)
    rows = read([config_key, *sources])
    by_key = {(r.get("PK"), r.get("SK")): r for r in rows if r.get("PK") is not None}
    config = by_key.get(config_key)
    if config is not None and config.get("status") in _NO_PERMISSION_STATUSES:
        return []
    if not user_id and not teams:
        # A pipeline actor has no user permissions; its set is the
        # ceiling and the cap, under the tenant's status.
        return sorted(GATEWAY_CEILING)
    out: list[str] = []
    for key in sources:
        for perm in (by_key.get(key) or {}).get("permissions", []) or []:
            if perm not in out:
                out.append(perm)
    return out


# ------------------------------------------------------------------ default adapters


def _clients_from_env() -> dict[str, str]:
    """``AGENTS_GATEWAY_CLIENTS``: ``clientId=name`` pairs, comma-separated."""
    out: dict[str, str] = {}
    for pair in os.environ.get("AGENTS_GATEWAY_CLIENTS", "").split(","):
        if "=" in pair:
            client_id, name = pair.split("=", 1)
            if client_id.strip() and name.strip():
                out[client_id.strip()] = name.strip()
    return out


#: One resource per container. Building one per call meant a new client and a
#: new TLS connection to DynamoDB on every run-contract authorization.
_DYNAMODB: Any = None


def _dynamodb() -> Any:
    global _DYNAMODB
    if _DYNAMODB is None:
        import boto3
        from botocore.config import Config

        _DYNAMODB = boto3.resource(
            "dynamodb",
            config=Config(
                connect_timeout=2, read_timeout=2, retries={"max_attempts": 2, "mode": "standard"}
            ),
        )
    return _DYNAMODB


def _trace_id(headers: dict[str, Any]) -> str:
    """The X-Ray trace id (``Root=``) of the gateway's call, if it sent one."""
    lowered = {str(k).lower(): str(v) for k, v in (headers or {}).items() if v is not None}
    for part in lowered.get("x-amzn-trace-id", "").split(";"):
        key, _, value = part.strip().partition("=")
        if key == "Root" and value:
            return value
    return ""


def _default_lookup(run_id: str) -> dict[str, Any] | None:
    """One Query on the agents table's run index (never a scan)."""
    from boto3.dynamodb.conditions import Key

    table = _dynamodb().Table(os.environ.get("AGENTS_TABLE_NAME", ""))
    resp = table.query(
        IndexName=RUN_INDEX_NAME,
        KeyConditionExpression=Key("GSI3PK").eq(f"RUN#{run_id}") & Key("GSI3SK").eq("RUN"),
        Limit=1,
    )
    items = resp.get("Items", [])
    if not items:
        return None
    projection = dict(items[0])
    # The projection carries no agent. The run row names it, so a write the
    # call makes can be attributed to the agent.
    pk = str(projection.get("PK") or "")
    if pk:
        row = (
            table.get_item(
                Key={"PK": pk, "SK": "META"},
                ProjectionExpression="agent_id, agent_version, session_id, #st.runtimeRoleName",
                ExpressionAttributeNames={"#st": "stream"},
            ).get("Item")
            or {}
        )
        for field in ("agent_id", "agent_version", "session_id"):
            if row.get(field):
                projection[field] = row[field]
        # The pinned deployment's runtime role: a caller proof on the run routes
        # must name it (service-caller-proof design, section 3).
        role = (row.get("stream") or {}).get("runtimeRoleName")
        if role:
            projection["runtime_role_name"] = role
    return projection


def _default_member_role(tenant_id: str, user_id: str) -> str | None:
    """The run user's active role in the tenant, read fresh (None: adds nothing)."""
    from grants_resolver import resolve_member_role

    return resolve_member_role(tenant_id, user_id)


def _default_read(keys: list[tuple[str, str]]) -> list[dict[str, Any]]:
    """reads: the tenant CONFIG row (tenants table) and RESOLVED_PERMISSIONS rows."""
    db = _dynamodb()
    tenants = os.environ.get("TENANTS_TABLE_NAME", "")
    permissions = os.environ.get("PERMISSIONS_TABLE_NAME", "")
    request: dict[str, dict[str, Any]] = {}
    for pk, sk in keys:
        table = tenants if sk == "CONFIG" else permissions
        if not table:
            continue
        request.setdefault(table, {"Keys": [], "ConsistentRead": True})["Keys"].append(
            {"PK": pk, "SK": sk}
        )
    rows: list[dict[str, Any]] = []
    for _ in range(3):
        if not request:
            break
        resp = db.batch_get_item(RequestItems=request)
        for items in resp.get("Responses", {}).values():
            rows.extend(items)
        request = resp.get("UnprocessedKeys") or {}
    if request:
        raise DependencyError("permission rows were not read")
    return rows


def _peek(token: str) -> dict[str, Any]:
    import jwt

    try:
        return jwt.decode(token, options={"verify_signature": False})
    except Exception:  # noqa: BLE001 — an unreadable token is not ours
        return {}


_verifier = None


def _default_verify(token: str) -> dict[str, Any]:
    """The JWT strategy's checks (JWKS signature, issuer, expiry, access token),
    with the client allowlist being the gateway clients."""
    global _verifier
    from strategies.jwt_strategy import JWTStrategy

    if _verifier is None:
        _verifier = JWTStrategy()
        _verifier.allowed_client_ids = set(_clients_from_env())
    return _verifier._verify_token(token).model_dump(by_alias=True)  # noqa: SLF001


def _expired(expires_at: Any, now: float) -> bool:
    if not expires_at:
        return False
    try:
        at = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
    except ValueError:
        return True
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    return at.timestamp() <= now


# ------------------------------------------------------------------ the strategy


class GatewayClientStrategy(BaseAuthStrategy):
    def __init__(
        self,
        *,
        clients: dict[str, str] | None = None,
        lookup: Callable[[str], dict[str, Any] | None] = _default_lookup,
        read: Callable[[list[tuple[str, str]]], list[dict[str, Any]]] = _default_read,
        verify: Callable[[str], dict[str, Any]] = _default_verify,
        peek: Callable[[str], dict[str, Any]] = _peek,
        now: Callable[[], float] = lambda: datetime.now(UTC).timestamp(),
        member_role: Callable[[str, str], str | None] | None = None,
    ) -> None:
        super().__init__(AuthStrategy.GATEWAY)
        self._clients = clients if clients is not None else _clients_from_env()
        self._lookup = lookup
        self._read = read
        self._verify = verify
        self._peek = peek
        self._now = now
        # The membership role is the baseline permission set.
        self._member_role = member_role or _default_member_role

    def can_handle(self, headers: dict[str, str]) -> bool:
        token = self._extract_bearer_token(headers)
        if not token or not self._clients:
            return False
        return str(self._peek(token).get("client_id") or "") in self._clients

    async def authenticate(self, headers: dict[str, str], **kwargs: Any) -> Principal:
        token = self._extract_bearer_token(headers)
        if not token:
            raise InvalidTokenError("No Bearer token found in Authorization header")
        try:
            claims = self._verify(token)
        except InvalidTokenError:
            raise
        except Exception as exc:  # noqa: BLE001 — a token that fails verification
            raise InvalidTokenError(f"Token validation failed: {type(exc).__name__}") from exc
        client = self._clients.get(str(claims.get("client_id") or ""))
        if client is None or claims.get("token_use") != "access":
            raise InvalidTokenError("not an access token of a gateway client")

        run_id = (self._get_header(headers, RUN_ID_HEADER) or "").strip()
        if not run_id:
            raise InvalidTokenError("a gateway call names its run")
        try:
            projection = self._lookup(run_id)
        except Exception as exc:  # noqa: BLE001 — DynamoDB fault or throttle
            raise DependencyError("the run lookup failed") from exc
        if projection is None:
            logger.warning("gateway run lookup miss", extra={"run_id": run_id})
            raise DependencyError("the run is not in the lookup yet")

        tenant_id = str(projection.get("tenant_id") or "")
        if not tenant_id or not str(projection.get("PK") or "").startswith(f"TENANT#{tenant_id}#"):
            raise InvalidTokenError("the run's key does not carry its tenant")
        if projection.get("status") not in OPEN_STATUSES or _expired(
            projection.get("expires_at"), self._now()
        ):
            raise InvalidTokenError("the run is not open")
        # The gateway path's lines carry the run, tenant and trace
        # once the run lookup returns (the handler drops them per request).
        try:
            logger.append_keys(
                runId=run_id,
                tenantId=tenant_id,
                **({"traceId": trace} if (trace := _trace_id(headers)) else {}),
            )
        except Exception:  # noqa: BLE001 — log keys never block an authorization
            pass
        token_tenant = claims.get("custom:tenant_id") or claims.get("tenant_id")
        if token_tenant and token_tenant != tenant_id:
            raise InvalidTokenError("the token's tenant is not the run's")

        actor = projection.get("actor") or {}
        user_id = str(actor.get("id") or "") if actor.get("type") == "user" else None
        teams_field = projection.get("teams") or {}
        teams = (
            list(teams_field.get("team_ids") or [])
            if isinstance(teams_field, dict)
            else list(teams_field)
        )
        cap_field = projection.get("cap")
        cap = cap_field.get("permissions") if isinstance(cap_field, dict) else cap_field

        try:
            role = self._member_role(tenant_id, user_id) if user_id else None
            resolved = resolve_effective_access(
                tenant_id=tenant_id, user_id=user_id, teams=teams, read=self._read, role=role
            )
        except DependencyError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise DependencyError("the permission read failed") from exc
        # Each ceiling permission the actor's grants cover, wildcards included
        # ("*:*", "assets:*"), then narrowed by the cap the same way.
        from permissions import permission_granted

        effective = sorted(p for p in GATEWAY_CEILING if permission_granted(resolved, p))
        if cap is not None:
            effective = [p for p in effective if permission_granted(list(cap), p)]

        logger.info(
            "gateway delegated call",
            extra={
                "client": client,
                "run_id": run_id,
                "tenant_id": tenant_id,
                "permissions": len(effective),
            },
        )
        return Principal(
            principal_type=PrincipalType.SERVICE,
            principal_id=client,
            tenant_id=tenant_id,
            teams=teams,
            permissions=effective,
            auth_strategy=AuthStrategy.GATEWAY,
            metadata={
                "on_behalf_of": {"user_id": user_id} if user_id else None,
                # The run's user is a tenant member, so the
                # authorizer reads their role for the per-object grant filters.
                "gateway_actor": bool(user_id),
                "run_id": run_id,
                "acting_service": client,
                # The run's agent, for owners that stamp a write origin: agent.
                "agent_id": str(projection.get("agent_id") or ""),
                "agent_version": str(projection.get("agent_version") or ""),
                "agent_session_id": str(projection.get("session_id") or ""),
                "run_kind": str(projection.get("run_kind") or ""),
            },
        )
