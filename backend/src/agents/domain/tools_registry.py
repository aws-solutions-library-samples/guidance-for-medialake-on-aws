"""ToolRegistry domain service.

Registration: ``agents.servers:create``, the owner check for the scope
and the tenant switch; a team server needs its team id. The request is refused
for a non-https endpoint, a transport other than streamable-http or a stdio
command, for a credential kind the caller may not choose, a
reserved API-key header, or malformed OAuth client inputs.
The server starts ``validating`` with a fresh ``serverKey`` claimed for the
whole deployment and its target name ``s-{serverKey}``.

Validation: the adapter connects through the gateway and hands the
discovered inventory to ``complete_validation``, which checks the endpoint's
addresses again after DNS, the MCP version and, for user-delegated servers,
the stored callback URL; then it scans every tool (effect class from the MCP
annotations, approval need ``policy``, an alias for a long or odd name, a
digest) and applies the tenant's approval default. Ten minutes in
``validating`` ends in ``failed-validation`` with reason ``timeout``.

Re-sync keeps the stricter of the new recorded and the existing
effective classification, quarantines a changed tool, and retires a
tool that is gone. Approval, overrides, suspend, resume and retire follow the
owner and permission checks below. Secrets (an API key, a client secret) are
returned to the adapter in the register result and never stored.

Pure domain logic: the repository, DNS resolution, the switches, the approval
defaults, the team-admin check, the clock and ids are injected.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlparse

from .errors import FabricError, ForbiddenError, NotFoundError, SharedErrorCode, UnprocessableError
from .models import (
    ApprovalNeed,
    CredentialKind,
    CredentialProfile,
    Health,
    McpServer,
    OwnerScope,
    RiskTier,
    ServerApprovalStatus,
    ServerStatus,
    ToolDefinition,
    ToolEffectClass,
    ToolStatus,
)

PLATFORM_AGENTS_MANAGE = "platform.agents:manage"
AGENTS_MANAGE = "agents:manage"
SERVERS_CREATE = "agents.servers:create"
SERVERS_DELETE = "agents.servers:delete"
SERVERS_EDIT = "agents.servers:edit"

#: The MCP versions a server must speak one of.
SUPPORTED_MCP_VERSIONS = frozenset({"2025-03-26", "2025-06-18", "2025-11-25", "2026-07-28"})
#: A server never stays validating longer than this.
VALIDATION_TIMEOUT = timedelta(minutes=10)
#: The server key alphabet (lowercase base32) and length.
SERVER_KEY_ALPHABET = "abcdefghijklmnopqrstuvwxyz234567"
SERVER_KEY_LENGTH = 8
SERVER_KEY_ATTEMPTS = 3
#: Headers an API key may never use, in any spelling.
RESERVED_HEADERS = frozenset(
    {"x-ml-run-id", "x-ml-action-id", "idempotency-key", "x-ml-idempotency-key"}
)
#: The model API's tool name limit and character set.
TOOL_NAME_MAX = 64
_TOOL_NAME_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")
_DISCOVERY_SUFFIXES = (
    "/.well-known/openid-configuration",
    "/.well-known/oauth-authorization-server",
)
_METADATA = {ipaddress.ip_address("169.254.169.254"), ipaddress.ip_address("fd00:ec2::254")}

#: The seeded medialake-api tools and their (effect class, approval need).
SEEDED_TOOL_CLASSES: dict[str, tuple[str, str]] = {
    **dict.fromkeys(
        (
            "search_assets",
            "get_asset",
            "list_pipelines",
            "get_pipeline",
            "list_pipeline_executions",
            "list_entities",
            "get_entity",
            "list_nodes",
            "get_node_version",
            "find_runnable_workflows",
            "get_model_job",
        ),
        ("read", "policy"),
    ),
    "update_asset_details": ("write", "always"),
    "run_workflow_on_asset": ("write", "always"),
    **dict.fromkeys(
        ("invoke_model", "generate_image", "generate_video", "generate_audio"), ("write", "policy")
    ),
}

_NEED_RANK = {ApprovalNeed.NEVER: 0, ApprovalNeed.POLICY: 1, ApprovalNeed.ALWAYS: 2}


def _effect_rank(effect: ToolEffectClass) -> int:
    return {ToolEffectClass.READ: 0, ToolEffectClass.WRITE: 1}.get(effect, 2)


# =============================================================================
# errors and inputs
# =============================================================================


class ToolValidationError(UnprocessableError):
    """422 with the failing field."""


class UnsafeAddress(ToolValidationError):
    """An endpoint or OAuth URL whose host is not a public address."""


class ResolveFailed(Exception):
    """The resolver could not resolve a host."""


class ToolOwnerCheckFailed(ForbiddenError):
    def __init__(self, message: str = "owner check failed") -> None:
        super().__init__(message)


@dataclass(frozen=True)
class ToolCaller:
    user_id: str = ""
    permissions: set[str] = field(default_factory=set)
    team_ids: list[str] = field(default_factory=list)


@dataclass
class RegisterResult:
    server: McpServer
    profile: CredentialProfile | None
    #: The API key or client secret for the adapter to write into the
    #: credential secret, then drop. Never stored.
    secret: str | None = None


@dataclass
class ResyncResult:
    server: McpServer
    quarantined: list[str] = field(default_factory=list)
    retired: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)


# =============================================================================
# pure helpers
# =============================================================================


def mint_server_key() -> str:
    return "".join(secrets.choice(SERVER_KEY_ALPHABET) for _ in range(SERVER_KEY_LENGTH))


def _addresses(raw: list[str]) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    out = []
    for value in raw:
        ip = ipaddress.ip_address(value)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        out.append(ip)
    return out


def check_url(
    url: str,
    resolve: Callable[[str], list[str]],
    *,
    approved_private: list[str] | None = None,
    field_name: str = "endpoint",
) -> None:
    """Https only, and every resolved address public.

    Loopback, link-local, metadata, unspecified, multicast and reserved
    addresses are always refused; private ones unless an approved range holds
    them. Every address the name resolves to is checked, so one private answer
    among public ones still fails.
    """
    if not isinstance(url, str) or len(url) > 2048:
        raise ToolValidationError(
            f"{field_name} must be a URL of at most 2048 characters", field=field_name
        )
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ToolValidationError(f"{field_name} must be https", field=field_name)
    host = parsed.hostname.strip("[]").lower()
    if host == "localhost" or host.endswith(".localhost"):
        raise UnsafeAddress(f"{field_name} may not be localhost", field=field_name)
    try:
        raw = [str(ipaddress.ip_address(host))]
    except ValueError:
        try:
            raw = list(resolve(host))
        except ResolveFailed as exc:
            raise UnsafeAddress(f"{field_name} host does not resolve", field=field_name) from exc
    if not raw:
        raise UnsafeAddress(f"{field_name} host does not resolve", field=field_name)
    approved = [ipaddress.ip_network(n) for n in approved_private or []]
    for ip in _addresses(raw):
        if (
            ip in _METADATA
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_unspecified
            or ip.is_multicast
            or ip.is_reserved
        ):
            raise UnsafeAddress(f"{field_name} resolves to a blocked address", field=field_name)
        if ip.is_private and not any(ip.version == n.version and ip in n for n in approved):
            raise UnsafeAddress(f"{field_name} resolves to a private address", field=field_name)


def alias_for(target_name: str, source_name: str) -> str | None:
    """The model-facing alias, or None when the gateway name is fine."""
    gateway = f"{target_name}___{source_name}"
    if len(gateway) <= TOOL_NAME_MAX and set(gateway) <= _TOOL_NAME_CHARS:
        return None
    digest = hashlib.sha256(source_name.encode("utf-8")).hexdigest()[:8]
    head = "".join(c if c in _TOOL_NAME_CHARS else "_" for c in source_name)
    head = head[: 52 - len(target_name)]
    return f"{target_name}___{head}_{digest}"


def tool_digest(tool: dict[str, Any]) -> str:
    keep = {
        k: tool.get(k)
        for k in ("name", "description", "inputSchema", "outputSchema", "annotations")
    }
    return (
        "sha256:"
        + hashlib.sha256(json.dumps(keep, sort_keys=True, default=str).encode()).hexdigest()
    )


def scanned_effect(tool: dict[str, Any]) -> ToolEffectClass:
    """The effect class the scan records, from the MCP tool annotations.

    MCP defaults: readOnlyHint false, destructiveHint true. So a tool that says
    nothing is recorded destructive, the strictest reading.
    """
    annotations = tool.get("annotations") or {}
    if annotations.get("readOnlyHint") is True:
        return ToolEffectClass.READ
    if annotations.get("destructiveHint", True) is not False:
        return ToolEffectClass.DESTRUCTIVE
    return ToolEffectClass.WRITE


def request_hash_body(body: dict[str, Any]) -> dict[str, Any]:
    """The body without secrets, for the idempotency request hash."""
    clean = dict(body)
    profile = dict(clean.get("credentialProfile") or {})
    for secret_field in ("apiKey", "clientSecret"):
        profile.pop(secret_field, None)
    clean["credentialProfile"] = profile
    return clean


def usable(server: McpServer, tool: ToolDefinition) -> bool:
    """A tool is usable only on an available, approved, not unhealthy server."""
    return (
        server.status is ServerStatus.AVAILABLE
        and server.approval_status is ServerApprovalStatus.APPROVED
        and server.health is not Health.UNHEALTHY
        and tool.status is ToolStatus.ACTIVE
    )


def _stricter_need(a: ApprovalNeed, b: ApprovalNeed) -> ApprovalNeed:
    return a if _NEED_RANK[a] > _NEED_RANK[b] else b


def _stricter_effect(new: ToolEffectClass, existing: ToolEffectClass) -> ToolEffectClass:
    # Equal rank keeps the existing effective value.
    return new if _effect_rank(new) > _effect_rank(existing) else existing


def _at(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _clean(text: Any) -> str:
    return text if isinstance(text, str) else ""


# =============================================================================
# the service
# =============================================================================


class ToolRegistryService:
    def __init__(
        self,
        repository: Any,
        *,
        clock: Callable[[], str],
        resolve: Callable[[str], list[str]],
        owner_kind_allowed: Callable[[str, str], bool],
        approval_defaults: dict[str, str],
        team_admin: Callable[[str, str], bool],
        ids: Callable[[], str],
        resource_prefix: str,
        environment: str,
        new_key: Callable[[], str] | None = None,
        approved_private: list[str] | None = None,
    ) -> None:
        self._repo = repository
        self._clock = clock
        self._resolve = resolve
        self._owner_kind_allowed = owner_kind_allowed
        self._defaults = approval_defaults
        self._team_admin = team_admin
        self._ids = ids
        self._prefix = resource_prefix
        self._env = environment
        self._new_key = new_key or mint_server_key
        self._approved_private = approved_private or []

    # ------------------------------------------------------------------ register

    def register(
        self, *, tenant_id: str, body: dict[str, Any], caller: ToolCaller
    ) -> RegisterResult:
        try:
            scope = OwnerScope(body.get("ownerScope"))
        except ValueError as exc:
            raise ToolValidationError(
                "ownerScope is not an owner scope", field="ownerScope"
            ) from exc
        team_id = body.get("teamId")
        if scope is OwnerScope.TEAM and not team_id:
            raise ToolValidationError("teamId is required for a team server", field="teamId")
        if scope is not OwnerScope.TEAM and team_id is not None:
            raise ToolValidationError("teamId is forbidden for a non-team server", field="teamId")
        if "command" in body or body.get("transport", "streamable-http") != "streamable-http":
            raise ToolValidationError(
                "only streamable-http is supported; stdio is refused", field="transport"
            )
        name = _clean(body.get("displayName")).strip()
        if not name or len(name) > 120:
            raise ToolValidationError(
                "displayName must be 1 to 120 characters", field="displayName"
            )
        endpoint = _clean(body.get("endpoint"))
        if urlparse(endpoint).scheme != "https":
            raise ToolValidationError("endpoint must be https", field="endpoint")

        self._require_create(scope, team_id, caller)
        raw_profile = dict(body.get("credentialProfile") or {"kind": "none"})
        kind = self._kind(raw_profile.get("kind"))
        self._require_kind(kind, scope, caller)
        # The address checks pass before the key is written;
        # validation checks again after the scan (DNS rebinding).
        check_url(endpoint, self._resolve, approved_private=self._approved_private)

        now = self._clock()
        owner_id = {
            OwnerScope.PLATFORM: "platform",
            OwnerScope.TENANT: tenant_id,
            OwnerScope.TEAM: str(team_id or ""),
            OwnerScope.USER: caller.user_id,
        }[scope]
        profile, secret = self._profile(kind, raw_profile, scope, owner_id, now)
        server_key = self._claim_key()
        server = McpServer(
            server_id=f"srv-{self._ids()}",
            owner_scope=scope,
            owner_id=owner_id,
            tenant_id=tenant_id,
            team_id=team_id,
            display_name=name,
            endpoint=endpoint,
            credential_profile_id=profile.credential_profile_id if profile else None,
            trust_level="platform" if scope is OwnerScope.PLATFORM else "tenant-managed",
            server_key=server_key,
            gateway_target_name=f"s-{server_key}",
            status=ServerStatus.VALIDATING,
            validating_since=now,
            created_by=caller.user_id,
            created_at=now,
        )
        # The server row first: inside the route's ``emitting`` it carries
        # McpServerRegistered, which names the server.
        self._repo.put_server(server)
        if profile is not None:
            self._repo.put_profile(profile)
        return RegisterResult(server=server, profile=profile, secret=secret)

    def _claim_key(self) -> str:
        for _ in range(SERVER_KEY_ATTEMPTS):
            key = self._new_key()
            if self._repo.claim_server_key(key):
                return key
        raise FabricError(
            SharedErrorCode.SERVICE_UNAVAILABLE,
            "no free server key; retry",
            http_status=503,
            details={"retryAfterSeconds": 1},
        )

    @staticmethod
    def _kind(raw: Any) -> CredentialKind:
        try:
            return CredentialKind(raw or "none")
        except ValueError as exc:
            raise ToolValidationError(
                f"unknown credential kind {raw!r}", field="credentialProfile.kind"
            ) from exc

    def _profile(
        self, kind: CredentialKind, raw: dict[str, Any], scope: OwnerScope, owner_id: str, now: str
    ) -> tuple[CredentialProfile | None, str | None]:
        oauth_fields = (
            "clientId",
            "clientSecret",
            "discoveryUrl",
            "issuer",
            "authorizationEndpoint",
            "tokenEndpoint",
        )
        if kind in (CredentialKind.NONE, CredentialKind.API_KEY) and any(
            f in raw for f in oauth_fields
        ):
            raise ToolValidationError(
                "OAuth client fields are only for m2m and user-delegated", field="credentialProfile"
            )
        if kind is CredentialKind.NONE:
            return None, None
        profile_id = self._ids()
        names = {
            "credential_provider_name": f"{self._prefix}-{self._env}-cp-{profile_id}",
            "credential_secret_name": f"{self._prefix}-{self._env}-agents-cred-{profile_id}",
        }
        base = {
            "credential_profile_id": profile_id,
            "kind": kind,
            "owner_scope": scope,
            "owner_id": owner_id,
            **names,
        }
        if kind is CredentialKind.API_KEY:
            key, header = raw.get("apiKey"), _clean(raw.get("apiKeyHeaderName")).strip()
            if not isinstance(key, str) or not key or not header:
                raise ToolValidationError(
                    "apiKey and apiKeyHeaderName are required", field="credentialProfile"
                )
            if header.lower() in RESERVED_HEADERS:
                raise ToolValidationError(
                    f"{header} is a reserved header", field="credentialProfile.apiKeyHeaderName"
                )
            return CredentialProfile(
                **base,
                api_key_header_name=header,
                api_key_prefix=raw.get("apiKeyPrefix"),
                api_key_set_at=now,
            ), key
        # m2m and user-delegated
        client_id, client_secret = raw.get("clientId"), raw.get("clientSecret")
        for label, value, limit in (
            ("clientId", client_id, 256),
            ("clientSecret", client_secret, 2048),
        ):
            if (
                not isinstance(value, str)
                or not 1 <= len(value) <= limit
                or any(ord(c) < 32 or ord(c) == 127 for c in value)
            ):
                raise ToolValidationError(
                    f"{label} must be 1 to {limit} characters with no control characters",
                    field=f"credentialProfile.{label}",
                )
        discovery = raw.get("discoveryUrl")
        endpoints = [raw.get(k) for k in ("issuer", "authorizationEndpoint", "tokenEndpoint")]
        if bool(discovery) == any(endpoints):
            raise ToolValidationError(
                "give discoveryUrl or issuer, authorizationEndpoint and tokenEndpoint",
                field="credentialProfile",
            )
        if discovery:
            check_url(
                discovery,
                self._resolve,
                approved_private=self._approved_private,
                field_name="discoveryUrl",
            )
            if not urlparse(discovery).path.endswith(_DISCOVERY_SUFFIXES):
                raise ToolValidationError(
                    "discoveryUrl must end with a .well-known metadata path", field="discoveryUrl"
                )
        else:
            if not all(endpoints):
                raise ToolValidationError(
                    "issuer, authorizationEndpoint and tokenEndpoint go together",
                    field="credentialProfile",
                )
            for label, url in zip(
                ("issuer", "authorizationEndpoint", "tokenEndpoint"), endpoints, strict=True
            ):
                check_url(
                    url, self._resolve, approved_private=self._approved_private, field_name=label
                )
        if not _clean(raw.get("provider")).strip():
            raise ToolValidationError(
                "provider is required for an OAuth credential", field="credentialProfile.provider"
            )
        return CredentialProfile(
            **base,
            provider=raw["provider"].strip(),
            scopes=[str(s) for s in raw.get("scopes") or []],
            client_id=client_id,
            discovery_url=discovery,
            issuer=endpoints[0],
            authorization_endpoint=endpoints[1],
            token_endpoint=endpoints[2],
            client_secret_set_at=now,
        ), client_secret

    # ------------------------------------------------------------------ validation

    def set_callback_url(self, server_id: str, url: str) -> CredentialProfile:
        """The callbackUrl CreateOauth2CredentialProvider returned."""
        server = self._get(server_id)
        profile = self._repo.get_profile(server.credential_profile_id or "")
        if profile is None:
            raise NotFoundError("no credential profile")
        updated = profile.model_copy(update={"callback_url": url})
        self._repo.put_profile(updated)
        return updated

    def complete_validation(self, server_id: str, report: dict[str, Any]) -> McpServer:
        """T2 or T3: the adapter's discovery result for a validating server."""
        server = self._get(server_id)
        reasons = self._check(server, report)
        if reasons:
            failed = server.model_copy(
                update={
                    "status": ServerStatus.FAILED_VALIDATION,
                    "validating_since": None,
                    "validation_report": {"reasons": reasons, "checkedAt": self._clock()},
                }
            )
            self._repo.put_server(failed)
            return failed
        tools, clashes = self._scan(server, report.get("tools") or [], existing={})
        for t in tools:
            self._repo.put_tool(t)
        approval = self._initial_approval(server)
        done = server.model_copy(
            update={
                "status": ServerStatus.AVAILABLE,
                "approval_status": approval,
                "validating_since": None,
                "risk_tier": _risk([t.effect_class for t in tools]),
                "inventory_version": server.inventory_version + 1,
                "validation_report": {
                    "reasons": [],
                    "clashes": clashes,
                    "toolCount": len(tools),
                    "protocolVersion": report.get("protocolVersion"),
                    "checkedAt": self._clock(),
                },
            }
        )
        self._repo.put_server(done)
        return done

    def expire_validation(self, server_id: str, *, now: str) -> McpServer | None:
        server = self._get(server_id)
        if server.status is not ServerStatus.VALIDATING or not server.validating_since:
            return None
        if _at(now) - _at(server.validating_since) < VALIDATION_TIMEOUT:
            return None
        failed = server.model_copy(
            update={
                "status": ServerStatus.FAILED_VALIDATION,
                "validating_since": None,
                "validation_report": {"reasons": ["timeout"], "checkedAt": now},
            }
        )
        self._repo.put_server(failed)
        return failed

    def _check(self, server: McpServer, report: dict[str, Any]) -> list[str]:
        reasons: list[str] = []
        if report.get("error") == "authorization-pending":
            # A user-delegated target waits for a user's consent before it can
            # be listed (CREATE_PENDING_AUTH); the scan cannot pass yet.
            reasons.append("authorization-pending")
        elif report.get("error"):
            reasons.append("unreachable")
        try:
            check_url(server.endpoint, self._resolve, approved_private=self._approved_private)
        except UnsafeAddress:
            reasons.append("unsafe-address")
        except ToolValidationError:
            reasons.append("invalid-endpoint")
        if not report.get("error") and report.get("protocolVersion") not in SUPPORTED_MCP_VERSIONS:
            reasons.append("unsupported-mcp-version")
        profile = self._repo.get_profile(server.credential_profile_id or "")
        if (
            profile is not None
            and profile.kind is CredentialKind.USER_DELEGATED
            and not profile.callback_url
        ):
            reasons.append("callback-url-missing")
        return reasons

    def _initial_approval(self, server: McpServer) -> ServerApprovalStatus:
        if server.owner_scope is OwnerScope.PLATFORM:
            return ServerApprovalStatus.PENDING
        default = self._defaults.get(server.owner_scope.value, "tenant-admin")
        if server.owner_scope is OwnerScope.TENANT and default != "tenant-admin":
            return ServerApprovalStatus.APPROVED
        return ServerApprovalStatus.APPROVED if default == "none" else ServerApprovalStatus.PENDING

    def _scan(
        self,
        server: McpServer,
        raw_tools: list[dict[str, Any]],
        *,
        existing: dict[str, ToolDefinition],
    ) -> tuple[list[ToolDefinition], list[str]]:
        target = server.gateway_target_name or ""
        seen: set[str] = set()
        out: list[ToolDefinition] = []
        clashes: list[str] = []
        for raw in sorted(raw_tools, key=lambda t: str(t.get("name") or "")):
            source = str(raw.get("name") or "")
            if not source:
                continue
            alias = alias_for(target, source)
            facing = alias or f"{target}___{source}"
            if facing in seen:
                clashes.append(source)
                continue
            seen.add(facing)
            recorded = scanned_effect(raw)
            prior = existing.get(source)
            effect = _stricter_effect(recorded, prior.effect_class) if prior else recorded
            need = (
                _stricter_need(ApprovalNeed.POLICY, prior.approval_need)
                if prior
                else ApprovalNeed.POLICY
            )
            digest = tool_digest(raw)
            changed = prior is not None and prior.digest != digest
            out.append(
                ToolDefinition(
                    tool_id=prior.tool_id if prior else f"tool-{self._ids()}",
                    version=str(int(prior.version) + 1)
                    if changed
                    else (prior.version if prior else "1"),
                    server_id=server.server_id,
                    tenant_id=server.tenant_id,
                    source_name=source,
                    alias=alias,
                    gateway_tool_name=f"{target}___{source}",
                    description=raw.get("description"),
                    input_schema=raw.get("inputSchema") or {},
                    output_schema=raw.get("outputSchema"),
                    recorded_effect_class=recorded,
                    recorded_approval_need=ApprovalNeed.POLICY,
                    effect_class=effect,
                    approval_need=need,
                    overridden_by=prior.overridden_by if prior else None,
                    overridden_at=prior.overridden_at if prior else None,
                    digest=digest,
                    status=ToolStatus.QUARANTINED
                    if changed
                    else (prior.status if prior else ToolStatus.ACTIVE),
                )
            )
        return out, clashes

    # ------------------------------------------------------------------ re-sync

    def resync(self, server_id: str, report: dict[str, Any], *, caller: ToolCaller) -> ResyncResult:
        server = self._get(server_id)
        self._require_manage(server, caller)
        if server.status is ServerStatus.RETIRED:
            raise FabricError(
                SharedErrorCode.CONFLICT, "a retired server cannot re-sync", http_status=409
            )
        reasons = self._check(server, report)
        now = self._clock()
        if reasons:
            update: dict[str, Any] = {"validation_report": {"reasons": reasons, "checkedAt": now}}
            if server.status is ServerStatus.SUSPENDED:
                update["failed_while_suspended"] = True  # kept for resume
            else:
                update["status"] = ServerStatus.FAILED_VALIDATION
            failed = server.model_copy(update=update)
            self._repo.put_server(failed)
            return ResyncResult(server=failed)
        existing = {
            t.source_name: t
            for t in self._repo.tools_of(server_id)
            if t.status is not ToolStatus.RETIRED
        }
        tools, clashes = self._scan(server, report.get("tools") or [], existing=existing)
        result = ResyncResult(server=server)
        names = {t.source_name for t in tools}
        for t in tools:
            prior = existing.get(t.source_name)
            if prior is None:
                result.added.append(t.tool_id)
            elif t.status is ToolStatus.QUARANTINED and prior.status is not ToolStatus.QUARANTINED:
                result.quarantined.append(t.tool_id)
            self._repo.put_tool(t)
        for source, prior in existing.items():
            if source not in names:
                self._repo.put_tool(prior.model_copy(update={"status": ToolStatus.RETIRED}))
                result.retired.append(prior.tool_id)
        status = server.status
        if status is ServerStatus.FAILED_VALIDATION:
            status = ServerStatus.AVAILABLE  # T8 then T2
        updated = server.model_copy(
            update={
                "status": status,
                "failed_while_suspended": False,
                "inventory_version": server.inventory_version + 1,
                "risk_tier": _risk([t.effect_class for t in tools]),
                "validation_report": {
                    "reasons": [],
                    "clashes": clashes,
                    "toolCount": len(tools),
                    "checkedAt": now,
                },
            }
        )
        self._repo.put_server(updated)
        result.server = updated
        return result

    # ------------------------------------------------------------------ approval

    def decide(self, server_id: str, *, approve: bool, caller: ToolCaller) -> McpServer:
        server = self._get(server_id)
        self._require_approver(server, caller)
        if server.approval_status is not ServerApprovalStatus.PENDING:
            raise FabricError(
                SharedErrorCode.CONFLICT, "the server is not pending approval", http_status=409
            )
        decided = server.model_copy(
            update={
                "approval_status": ServerApprovalStatus.APPROVED
                if approve
                else ServerApprovalStatus.REJECTED
            }
        )
        self._repo.put_server(decided)
        return decided

    # ------------------------------------------------------------------ tools

    def change_tool(
        self,
        tool_id: str,
        *,
        caller: ToolCaller,
        effect_class: str | None = None,
        approval_need: str | None = None,
    ) -> ToolDefinition:
        tool = self._tool(tool_id)
        self._require_approver(self._get(tool.server_id), caller)
        update: dict[str, Any] = {}
        if approval_need is not None:
            try:
                need = ApprovalNeed(approval_need)
            except ValueError as exc:
                raise ToolValidationError("unknown approvalNeed", field="approvalNeed") from exc
            if _NEED_RANK[need] < _NEED_RANK[tool.approval_need]:
                raise ToolValidationError(
                    "an approval need is only made stricter", field="approvalNeed"
                )
            if need is not tool.approval_need:
                update["approval_need"] = need
        if effect_class is not None:
            try:
                effect = ToolEffectClass(effect_class)
            except ValueError as exc:
                raise ToolValidationError("unknown effectClass", field="effectClass") from exc
            if effect is not tool.effect_class:
                if _effect_rank(effect) <= _effect_rank(tool.effect_class):
                    raise ToolValidationError(
                        "an effect class is only made stricter", field="effectClass"
                    )
                update["effect_class"] = effect
        if not update:
            return tool
        update.update(overridden_by=caller.user_id, overridden_at=self._clock())
        changed = tool.model_copy(update=update)
        self._repo.put_tool(changed)
        return changed

    def release_tool(self, tool_id: str, *, caller: ToolCaller) -> ToolDefinition:
        tool = self._tool(tool_id)
        self._require_approver(self._get(tool.server_id), caller)
        if tool.status is not ToolStatus.QUARANTINED:
            raise FabricError(
                SharedErrorCode.CONFLICT, "the tool is not quarantined", http_status=409
            )
        released = tool.model_copy(update={"status": ToolStatus.ACTIVE})
        self._repo.put_tool(released)
        return released

    # ------------------------------------------------------------------ suspend, resume, retire

    def suspend(
        self, server_id: str, *, caller: ToolCaller, reason: str | None = None
    ) -> McpServer:
        server = self._get(server_id)
        self._require_manage(server, caller)
        if server.status is not ServerStatus.AVAILABLE:
            raise FabricError(
                SharedErrorCode.CONFLICT, "only an available server is suspended", http_status=409
            )
        suspended = server.model_copy(
            update={"status": ServerStatus.SUSPENDED, "suspended_reason": reason}
        )
        self._repo.put_server(suspended)
        return suspended

    def resume(self, server_id: str, *, caller: ToolCaller) -> McpServer:
        server = self._get(server_id)
        self._require_manage(server, caller)
        if server.status is not ServerStatus.SUSPENDED:
            raise FabricError(
                SharedErrorCode.CONFLICT, "only a suspended server is resumed", http_status=409
            )
        status = (
            ServerStatus.FAILED_VALIDATION
            if server.failed_while_suspended
            else ServerStatus.AVAILABLE
        )
        resumed = server.model_copy(
            update={"status": status, "suspended_reason": None, "failed_while_suspended": False}
        )
        self._repo.put_server(resumed)
        return resumed

    def retire(
        self, server_id: str, *, caller: ToolCaller
    ) -> tuple[McpServer, list[tuple[str, str]]]:
        """Retire, and the teardown in order: target, provider, secret."""
        server = self._get(server_id)
        if server.status is ServerStatus.VALIDATING:
            raise FabricError(
                SharedErrorCode.CONFLICT, "the server is still validating", http_status=409
            )
        self._require_retire(server, caller)
        if server.status is ServerStatus.RETIRED:
            return server, []
        retired = server.model_copy(update={"status": ServerStatus.RETIRED})
        self._repo.put_server(retired)
        for tool in self._repo.tools_of(server_id):
            if tool.status is not ToolStatus.RETIRED:
                self._repo.put_tool(tool.model_copy(update={"status": ToolStatus.RETIRED}))
        return retired, self.teardown_steps(server)

    def teardown_steps(self, server: McpServer) -> list[tuple[str, str]]:
        """The order target, provider, secret."""
        teardown: list[tuple[str, str]] = []
        if server.gateway_target_id or server.gateway_target_name:
            teardown.append(
                ("gateway_target", server.gateway_target_id or server.gateway_target_name or "")
            )
        profile = self._repo.get_profile(server.credential_profile_id or "")
        if profile is not None:
            if profile.credential_provider_name:
                teardown.append(("credential_provider", profile.credential_provider_name))
            if profile.credential_secret_name:
                teardown.append(("secret", profile.credential_secret_name))
        return teardown

    def provider_kind(self, server: McpServer) -> str | None:
        profile = self._repo.get_profile(server.credential_profile_id or "")
        return profile.kind.value if profile else None

    def mark_teardown_pending(self, server_id: str, *, pending: bool) -> None:
        server = self._get(server_id)
        if server.teardown_pending != pending:
            self._repo.put_server(server.model_copy(update={"teardown_pending": pending}))

    # ------------------------------------------------------------------ owner checks

    def _require_create(self, scope: OwnerScope, team_id: Any, caller: ToolCaller) -> None:
        if SERVERS_CREATE not in caller.permissions:
            raise ToolOwnerCheckFailed("registering a server needs agents.servers:create")
        if scope is OwnerScope.PLATFORM:
            if PLATFORM_AGENTS_MANAGE not in caller.permissions:
                raise ToolOwnerCheckFailed("a platform server needs platform.agents:manage")
            return
        if scope is OwnerScope.TENANT:
            if AGENTS_MANAGE not in caller.permissions:
                raise ToolOwnerCheckFailed("a tenant server needs agents:manage")
            return
        if not self._owner_kind_allowed(scope.value, "servers"):
            raise ToolOwnerCheckFailed(f"the tenant does not allow {scope.value}-owned servers")
        if (
            scope is OwnerScope.TEAM
            and AGENTS_MANAGE not in caller.permissions
            and not self._team_admin(str(team_id), caller.user_id)
        ):
            raise ToolOwnerCheckFailed("a team server needs agents:manage or that team's admin")

    @staticmethod
    def _require_kind(kind: CredentialKind, scope: OwnerScope, caller: ToolCaller) -> None:
        """Which callers may store each credential kind: a tenant admin, except
        for a user's own API key."""
        if kind in (CredentialKind.NONE, CredentialKind.USER_DELEGATED):
            return
        admin = AGENTS_MANAGE in caller.permissions or PLATFORM_AGENTS_MANAGE in caller.permissions
        if admin:
            return
        if kind is CredentialKind.API_KEY and scope is OwnerScope.USER:
            return
        raise ToolOwnerCheckFailed(f"credential kind {kind.value} needs a tenant admin")

    @staticmethod
    def _require_manage(server: McpServer, caller: ToolCaller) -> None:
        """Suspend, resume and re-sync — operators on platform servers, tenant admins on the rest."""
        needed = (
            PLATFORM_AGENTS_MANAGE if server.owner_scope is OwnerScope.PLATFORM else AGENTS_MANAGE
        )
        if needed not in caller.permissions:
            raise ToolOwnerCheckFailed(f"this needs {needed}")

    _require_approver = _require_manage  # The same callers decide

    def require_edit(self, server: McpServer, caller: ToolCaller) -> None:
        """Who may edit a server: a rename or a credential rotation.

        The same owners as a retire, under ``agents.servers:edit``.
        """
        if SERVERS_EDIT not in caller.permissions:
            raise ToolOwnerCheckFailed("editing a server needs agents.servers:edit")
        self._require_retire(
            server,
            ToolCaller(
                user_id=caller.user_id,
                permissions={*caller.permissions, SERVERS_DELETE},
                team_ids=caller.team_ids,
            ),
        )

    def may_read_activity(self, server: McpServer, caller: ToolCaller) -> bool:
        """Whoever may manage the server reads its activity.

        An operator for a platform server; a tenant admin for a tenant server; a
        tenant admin or that team's admin for a team server; the owner for a
        personal server.
        """
        scope = server.owner_scope
        if scope is OwnerScope.PLATFORM:
            return PLATFORM_AGENTS_MANAGE in caller.permissions
        if AGENTS_MANAGE in caller.permissions:
            return True
        if scope is OwnerScope.TEAM:
            return bool(server.team_id) and self._team_admin(server.team_id or "", caller.user_id)
        if scope is OwnerScope.USER:
            return bool(caller.user_id) and server.owner_id == caller.user_id
        return False

    def _require_retire(self, server: McpServer, caller: ToolCaller) -> None:
        """Who may retire a server; an owner-kind switch that is off never refuses a retire."""
        if SERVERS_DELETE not in caller.permissions:
            raise ToolOwnerCheckFailed("retiring a server needs agents.servers:delete")
        scope = server.owner_scope
        if scope is OwnerScope.PLATFORM:
            if PLATFORM_AGENTS_MANAGE not in caller.permissions:
                raise ToolOwnerCheckFailed("a platform server needs platform.agents:manage")
            return
        if AGENTS_MANAGE in caller.permissions:
            return
        if scope is OwnerScope.TEAM and self._team_admin(server.team_id or "", caller.user_id):
            return
        if scope is OwnerScope.USER and server.owner_id == caller.user_id and caller.user_id:
            return
        raise ToolOwnerCheckFailed("you may not retire this server")

    # ------------------------------------------------------------------ internal

    def _get(self, server_id: str) -> McpServer:
        server = self._repo.get_server(server_id)
        if server is None:
            raise NotFoundError(f"unknown server {server_id}")
        return server

    def _tool(self, tool_id: str) -> ToolDefinition:
        tool = self._repo.get_tool(tool_id)
        if tool is None:
            raise NotFoundError(f"unknown tool {tool_id}")
        return tool


def _risk(effects: list[ToolEffectClass]) -> RiskTier:
    ranks = [_effect_rank(e) for e in effects]
    if any(r >= 2 for r in ranks):
        return RiskTier.HIGH
    if any(r == 1 for r in ranks):
        return RiskTier.MEDIUM
    return RiskTier.LOW
