"""the gateway interceptor's decisions.

Pure functions over plain facts. The handler reads the run, its pinned tools
and the live tool and server status, then asks ``decide`` what to do with one
MCP request; for a list or search result it asks ``filter_listing`` /
``filter_search_result``; for a ``tools/call`` answer it asks
``response_outcome``. Zero AWS imports.

- Methods: a fixed open set passes without policy; list methods are
  filtered; ``tools/call``, ``prompts/get`` and ``resources/read`` are
  authorized; ``tasks/*`` and anything else are METHOD_NOT_ALLOWED.
- Run binding: a chat run's actor and tenant are the token's ``sub`` and
  tenant; a task or child run is called by the machine client. Only a
  ``starting`` or ``running`` run is open.
- Reference headers: read by any spelling; two spellings of one name
  are refused. The interceptor drops every inbound copy (and the retired
  ``X-ML-Idempotency-Key``) and returns its own values under the canonical
  names.
- Keys: every ``tools/call`` carries ``{runId}:{toolCallId}``
  for the bound run; other methods may carry one for the bound run or get a
  minted ``{runId}:{uuid}``. The Media Lake target receives the key as it is;
  an MCP server target receives its SHA-256 hex digest only.
- Authorization: the item must be in the run's pinned tools and, read
  live, active on an available, healthy server; a quarantined tool is
  TOOL_QUARANTINED. A task or child run's grant narrows further.
- Approval: ``always``, or ``policy`` with an effect class on the
  pinned list, answers APPROVAL_REQUIRED unless the call carries the action the
  retry rule accepted.
- Fail closed: an unreadable dependency refuses every non-open method.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

OPEN_METHODS = frozenset(
    {
        "initialize",
        "ping",
        "notifications/initialized",
        "notifications/cancelled",
        "server/discover",
        "subscriptions/listen",
    }
)
FILTERED_METHODS = frozenset(
    {"tools/list", "prompts/list", "resources/list", "resources/templates/list"}
)
AUTHORIZED_METHODS = frozenset({"tools/call", "prompts/get", "resources/read"})
PROTOCOL_VERSIONS = frozenset({"2025-03-26", "2025-06-18", "2025-11-25", "2026-07-28"})

MEDIA_LAKE_TARGET = "medialake-api"
GATEWAY_SEARCH_TOOL = "x_amz_bedrock_agentcore_search"
SEPARATOR = "___"

RUN_ID = "X-ML-Run-Id"
ACTION_ID = "X-ML-Action-Id"
IDEMPOTENCY_KEY = "Idempotency-Key"
_REFERENCE = {
    RUN_ID.lower(): RUN_ID,
    ACTION_ID.lower(): ACTION_ID,
    IDEMPOTENCY_KEY.lower(): IDEMPOTENCY_KEY,
}
_RETIRED = "x-ml-idempotency-key"
OPEN_RUN_STATUSES = frozenset({"starting", "running"})
DEFAULT_APPROVAL_REQUIRED = frozenset(
    {
        "destructive",
        "external-publish",
        "permission-change",
        "protected-export",
        "external-message",
        "oauth-scope",
        "high-cost-run",
    }
)


# =============================================================================
# facts
# =============================================================================


@dataclass(frozen=True)
class Caller:
    """The gateway-verified token's claims (CUSTOM_JWT already checked it)."""

    sub: str
    tenant_id: str
    client_id: str
    machine: bool


@dataclass(frozen=True)
class RunFacts:
    run_id: str
    tenant_id: str
    kind: str  # chat | task | child | external
    status: str
    actor_id: str
    #: The gateway tool names the run pinned at start.
    allowed_tools: list[str]
    #: A task or child run's grant (gateway tool names or tool ids); None = no grant.
    grant: list[str] | None = None
    approval_required: frozenset[str] = DEFAULT_APPROVAL_REQUIRED
    #: An external run's client id; None for other kinds.
    client_id: str | None = None


@dataclass(frozen=True)
class ToolLive:
    """A tool's live status, read on this call."""

    status: str = "active"
    server_status: str = "available"
    health: str = "unknown"
    effect_class: str = "read"
    approval_need: str = "policy"
    #: The MCP server behind the tool ("" for the Media Lake target), for the
    #: call's audit record.
    server_id: str = ""


@dataclass
class Request:
    method: str
    rpc_id: Any
    params: dict[str, Any]
    protocol_version: str | None
    run_id: str | None
    action_id: str | None
    idempotency_key: str | None
    ambiguous: bool
    #: Inbound headers other than the reference names and Authorization.
    passthrough: dict[str, str] = field(default_factory=dict)

    @property
    def tool_name(self) -> str:
        return str(self.params.get("name") or self.params.get("uri") or "")


@dataclass
class Decision:
    allow: bool
    code: str | None = None
    message: str = ""
    target: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    minted_key: str | None = None
    approval: dict[str, Any] | None = None


# =============================================================================
# parsing
# =============================================================================


def parse_request(headers: dict[str, Any] | None, body: dict[str, Any] | None) -> Request:
    """Read the JSON-RPC body and the reference headers by any spelling."""
    seen: dict[str, set[str]] = {}
    protocol = None
    passthrough: dict[str, str] = {}
    for name, value in (headers or {}).items():
        lower = str(name).lower()
        text = str(value).strip() if value is not None else ""
        if lower in _REFERENCE:
            seen.setdefault(lower, set()).add(text)
        elif lower == _RETIRED or lower == "authorization":
            continue
        else:
            if lower == "mcp-protocol-version":
                protocol = text
            passthrough[name] = text
    ambiguous = any(len(values) > 1 for values in seen.values())

    def one(name: str) -> str | None:
        values = seen.get(name.lower())
        return next(iter(values)) if values and len(values) == 1 else None

    body = body or {}
    params = body.get("params")
    return Request(
        method=str(body.get("method") or ""),
        rpc_id=body.get("id"),
        params=params if isinstance(params, dict) else {},
        protocol_version=protocol,
        run_id=one(RUN_ID) or None,
        action_id=one(ACTION_ID) or None,
        idempotency_key=one(IDEMPOTENCY_KEY) or None,
        ambiguous=ambiguous,
        passthrough=passthrough,
    )


def method_class(method: str) -> str:
    if method in OPEN_METHODS:
        return "open"
    if method in FILTERED_METHODS:
        return "filtered"
    if method in AUTHORIZED_METHODS:
        return "authorized"
    return "refused"


def protocol_ok(version: str | None) -> bool:
    """No header means 2025-03-26."""
    return version is None or version == "" or version in PROTOCOL_VERSIONS


def target_of(gateway_tool_name: str) -> str | None:
    """The target a gateway tool name belongs to (``{target}___{tool}``)."""
    if SEPARATOR not in gateway_tool_name:
        return None
    return gateway_tool_name.split(SEPARATOR, 1)[0] or None


def digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


# =============================================================================
# the request decision
# =============================================================================


def _deny(code: str, message: str) -> Decision:
    return Decision(allow=False, code=code, message=message)


def is_registry_scan(req: Request, caller: Caller) -> bool:
    """ToolRegistry's scan and health probe: tools/list by the machine
    client with no run. It sees the gateway's whole list; it never calls a tool."""
    return req.method == "tools/list" and caller.machine and not req.run_id


def bind(caller: Caller, run: RunFacts | None) -> Decision | None:
    """run_binding; None when the run binds."""
    if run is None or run.status not in OPEN_RUN_STATUSES:
        return _deny("RUN_NOT_OPEN", "the run is not open")
    if run.kind == "chat":
        if caller.machine or caller.sub != run.actor_id or caller.tenant_id != run.tenant_id:
            return _deny("ACTOR_MISMATCH", "the token is not the run's actor")
        return None
    if run.kind == "external":
        # The run's own user and tenant, through its own client.
        if (
            caller.machine
            or caller.sub != run.actor_id
            or caller.tenant_id != run.tenant_id
            or caller.client_id != run.client_id
        ):
            return _deny("ACTOR_MISMATCH", "the token is not the external run's user and client")
        return None
    if not caller.machine:
        return _deny("ACTOR_MISMATCH", "a task or child run is called by the machine client")
    return None


def _authorize(req: Request, run: RunFacts, live: dict[str, ToolLive]) -> Decision | None:
    """The live-status check for one item; None when it is allowed."""
    name = req.tool_name
    if name not in run.allowed_tools:
        return _deny("POLICY_DENIED", "the tool is not available in this run")
    if run.grant is not None and name not in run.grant:
        return _deny("POLICY_DENIED", "the tool is outside the run's grant")
    state = live.get(name)
    if state is None:
        return _deny("POLICY_DENIED", "the tool's status could not be read")
    if state.status == "quarantined":
        return _deny("TOOL_QUARANTINED", "the tool changed and waits for review")
    if (
        state.status != "active"
        or state.server_status != "available"
        or state.health == "unhealthy"
    ):
        return _deny("POLICY_DENIED", "the tool's server is not available")
    return None


def needs_approval(state: ToolLive, run: RunFacts) -> bool:
    """The pinned-tools check against the run's pinned list."""
    if state.approval_need == "always":
        return True
    if state.approval_need == "never":
        return False
    return state.effect_class in run.approval_required


def decide(
    req: Request,
    caller: Caller,
    run: RunFacts | None,
    live: dict[str, ToolLive],
    *,
    accepted_action: str | None = None,
    enforce_approvals: bool = True,
    new_uuid: Callable[[], str] = lambda: str(uuid.uuid4()),
) -> Decision:
    kind = method_class(req.method)
    if kind == "refused":
        return _deny("METHOD_NOT_ALLOWED", f"{req.method or 'the method'} is not accepted")
    if not protocol_ok(req.protocol_version):
        return _deny("METHOD_NOT_ALLOWED", "the MCP protocol version is not accepted")
    if req.ambiguous:
        return _deny("POLICY_DENIED", "a reference header is sent twice in different spellings")

    if is_registry_scan(req, caller):
        minted = new_uuid()
        return Decision(allow=True, minted_key=minted, headers={IDEMPOTENCY_KEY: digest(minted)})

    if kind == "open" and not req.run_id:
        # No bound run: the minted key is the UUID alone.
        minted = new_uuid()
        return Decision(allow=True, minted_key=minted, headers={IDEMPOTENCY_KEY: digest(minted)})

    refused = (
        bind(caller, run)
        if req.run_id == (run.run_id if run else None)
        else _deny("RUN_NOT_OPEN", "the call names no open run")
    )
    if refused is not None:
        return refused
    assert run is not None

    # The key names the bound run; a tools/call must carry one.
    key = req.idempotency_key
    if key is not None and not key.startswith(f"{run.run_id}:"):
        return _deny("POLICY_DENIED", "the Idempotency-Key names another run")
    # An external client sends no key; the interceptor mints one.
    if req.method == "tools/call" and key is None and run.kind != "external":
        return _deny("POLICY_DENIED", "a tool call carries no Idempotency-Key")
    minted = None
    if key is None:
        minted = f"{run.run_id}:{new_uuid()}"
        key = minted

    # An X-ML-Action-Id must be the action the retry rule accepted.
    if req.action_id is not None and req.action_id != accepted_action:
        return _deny("POLICY_DENIED", "the X-ML-Action-Id names no approved action")

    target = None
    approval = None
    if req.method == "tools/call" and req.tool_name == GATEWAY_SEARCH_TOOL:
        # The gateway answers its own search tool; the RESPONSE hook
        # filters that answer to the run's tools. No target is named.
        return Decision(allow=True, headers={IDEMPOTENCY_KEY: digest(key)}, minted_key=minted)
    if kind == "authorized":
        refused = _authorize(req, run, live)
        if refused is not None:
            return refused
        target = target_of(req.tool_name)
        state = live[req.tool_name]
        if (
            enforce_approvals
            and req.method == "tools/call"
            and needs_approval(state, run)
            and accepted_action is None
        ):
            approval = {"effectClass": state.effect_class, "toolRef": req.tool_name}
            return Decision(
                allow=False,
                code="APPROVAL_REQUIRED",
                message="this call needs approval",
                target=target,
                approval=approval,
            )

    if target == MEDIA_LAKE_TARGET:
        headers = {RUN_ID: run.run_id, IDEMPOTENCY_KEY: key}
        if accepted_action is not None and req.action_id == accepted_action:
            headers[ACTION_ID] = accepted_action
    else:
        # MCP server targets, and any request whose target cannot be named, get
        # the digest only, so no run id reaches a third party.
        headers = {IDEMPOTENCY_KEY: digest(key)}
    return Decision(allow=True, target=target, headers=headers, minted_key=minted)


def fail_closed(method: str) -> Decision:
    """A dependency fault refuses everything but the open methods."""
    if method_class(method) == "open":
        return Decision(allow=True)
    return _deny("POLICY_DENIED", "the call could not be authorized")


def error_result(decision: Decision, *, rpc_id: Any) -> dict[str, Any]:
    """deny output: an MCP error result with structuredContent { code, message }."""
    content: dict[str, Any] = {"code": decision.code, "message": decision.message}
    if decision.approval:
        content.update(decision.approval)
    return {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "result": {
            "isError": True,
            "content": [{"type": "text", "text": json.dumps(content)}],
            "structuredContent": content,
        },
    }


# =============================================================================
# the RESPONSE hook
# =============================================================================


def visible(name: str, run: RunFacts, live: dict[str, ToolLive]) -> bool:
    """In the run's pinned set and, read live, usable."""
    if name not in run.allowed_tools:
        return False
    if run.grant is not None and name not in run.grant:
        return False
    state = live.get(name)
    return (
        state is not None
        and state.status == "active"
        and state.server_status == "available"
        and state.health != "unhealthy"
    )


_LIST_KEYS = {
    "tools/list": "tools",
    "prompts/list": "prompts",
    "resources/list": "resources",
    "resources/templates/list": "resourceTemplates",
}


def filter_listing(
    method: str, result: dict[str, Any], run: RunFacts, live: dict[str, ToolLive]
) -> dict[str, Any]:
    key = _LIST_KEYS.get(method)
    if key is None or not isinstance(result, dict):
        return result
    items = result.get(key) or []
    kept = [i for i in items if visible(str(i.get("name") or i.get("uri") or ""), run, live)]
    return {**result, key: kept}


def filter_search_result(
    result: dict[str, Any], run: RunFacts, live: dict[str, ToolLive]
) -> dict[str, Any]:
    """The gateway's search tool answers tools as JSON text; filter them too."""
    content = []
    for part in result.get("content") or []:
        if part.get("type") == "text":
            try:
                doc = json.loads(part.get("text") or "")
            except ValueError:
                doc = None
            if isinstance(doc, dict) and isinstance(doc.get("tools"), list):
                doc["tools"] = [
                    t for t in doc["tools"] if visible(str(t.get("name") or ""), run, live)
                ]
                part = {**part, "text": json.dumps(doc)}
        content.append(part)
    out = {**result, "content": content}
    if isinstance(result.get("structuredContent"), dict) and isinstance(
        result["structuredContent"].get("tools"), list
    ):
        out["structuredContent"] = {
            **result["structuredContent"],
            "tools": [
                t
                for t in result["structuredContent"]["tools"]
                if visible(str(t.get("name") or ""), run, live)
            ],
        }
    return out


def response_outcome(method: str, body: dict[str, Any], status_code: int) -> str | None:
    """The terminal outcome of a tools/call for its action (response_hook)."""
    if method != "tools/call":
        return None
    if status_code >= 400 or (isinstance(body, dict) and body.get("error")):
        return "failed"
    result = (body or {}).get("result") or {}
    return "failed" if result.get("isError") else "succeeded"


def lift_refusal(tool_name: str, result: dict[str, Any]) -> dict[str, Any]:
    """A Media Lake refusal answered 200 ``{status: refused, error}`` becomes
    The delegation MCP error result (isError with structuredContent { code, message })."""
    if target_of(tool_name) != MEDIA_LAKE_TARGET or not isinstance(result, dict):
        return result
    for part in result.get("content") or []:
        if part.get("type") != "text":
            continue
        try:
            doc = json.loads(part.get("text") or "")
        except ValueError:
            continue
        data = doc.get("data") if isinstance(doc, dict) else None
        error = (data or {}).get("error") if isinstance(data, dict) else None
        if (
            isinstance(data, dict)
            and data.get("status") == "refused"
            and isinstance(error, dict)
            and error.get("code")
        ):
            content = {"code": str(error["code"]), "message": str(error.get("message") or "")}
            return {
                "isError": True,
                "content": [{"type": "text", "text": json.dumps(content)}],
                "structuredContent": content,
            }
    return result


# =============================================================================
# the external profile
# =============================================================================


def external_client_ids(external_client_id: str, families_json: str) -> frozenset[str]:
    """The Cognito clients whose tokens the external gateway takes: the external
    public client and the OAuth front's per-family clients.

    ``families_json`` is ``{family: client id}`` from McpAccessStack; anything
    unreadable admits only the external public client.
    """
    import json

    ids = {external_client_id} if external_client_id else set()
    try:
        families = json.loads(families_json or "{}")
    except ValueError:
        families = {}
    if isinstance(families, dict):
        ids |= {str(v) for v in families.values() if v}
    return frozenset(ids)


def external_caller_refusal(
    caller: Caller, *, external_client_id: str | frozenset[str], enabled: bool
) -> Decision | None:
    """The external gateway takes only external clients' tokens
    (the external public client and the MCP client families), and only for a
    tenant that enabled external clients."""
    allowed = (
        frozenset({external_client_id})
        if isinstance(external_client_id, str)
        else external_client_id
    )
    if caller.machine or caller.client_id not in allowed:
        return _deny("ACTOR_MISMATCH", "only the external client's tokens are accepted here")
    if not enabled:
        return _deny("POLICY_DENIED", "external MCP clients are not enabled for this tenant")
    return None


def external_listing(names: list[str], *, allowed_tool_ids: list[str]) -> list[str]:
    """The Media Lake tools in allowedToolIds plus the three agent-run
    tools; registered MCP servers are not offered. A filter, never a grant."""
    from .external_runs import EXTERNAL_RUN_TOOLS

    prefix = f"{MEDIA_LAKE_TARGET}___"
    keep = set(allowed_tool_ids) | {f"{prefix}{t}" for t in EXTERNAL_RUN_TOOLS}
    return [n for n in names if n.startswith(prefix) and n in keep]
