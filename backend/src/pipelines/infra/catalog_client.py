"""Nodes catalog client — SigV4-signed HTTP client for the Nodes Service API.

Design-time and deploy-time resolution of node definitions from the live
Nodes catalog. This is the ONLY sanctioned way for the Pipelines Service to
read node truth (catalog-driven deploy):

* **Design time** — pipeline save/validate and the canvas resolve node
  definitions through this client.
* **Deploy time** — the Deploy Lambda resolves artifact refs, execution
  patterns, connection handles, and runtime profiles through this client
  and *bakes* them into the provisioned resources.
* **Execution time** — NEVER. No execution-path module may import this
  client; everything a running pipeline needs is compiled at deploy.
  ``backend/tests/pipelines/test_catalog_boundaries.py`` enforces this.

Fail-closed contract: when the catalog is unreachable, times out, returns a
5xx, or the circuit breaker is open, every method raises
:class:`CatalogUnavailableError`. There is no silent fallback.

Cross-service calls go through the shared API Gateway using IAM SigV4
(``execute-api``) — the same pattern as ``prompts/infra/sigv4.py``.

"""

from __future__ import annotations

import json
import os
from typing import Any

import botocore.session
import requests
from aws_lambda_powertools import Logger
from botocore.awsrequest import AWSRequest

from shared_utilities.api_helpers import to_snake_case_dict
from shared_utilities.exceptions import CircuitBreakerOpenError
from shared_utilities.resilience import CircuitBreaker, CircuitBreakerConfig
from shared_utilities.service_signing import sign_platform_request
from shared_utilities.service_urls import base_url_configured, get_base_url

logger = Logger(child=True)

__all__ = [
    "CatalogError",
    "CatalogNodeDefinition",
    "CatalogUnavailableError",
    "ConnectionHandleView",
    "NodeConnectionsView",
    "NodeNotFoundError",
    "NodesCatalogClient",
    "get_catalog_client",
    "reset_catalog_client",
    "resolve_definitions_for_validation",
]

_SIGV4_SERVICE = "execute-api"
# Endpoint resolution lives in shared_utilities.service_urls.
_ENDPOINT_ENV = "PLATFORM_API_BASE_URL"
_DEFAULT_TIMEOUT_SECONDS = 10.0


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class CatalogError(Exception):
    """Base error for Nodes catalog client failures."""


class CatalogUnavailableError(CatalogError):
    """The Nodes catalog cannot be reached — callers MUST fail closed.

    Raised on network errors, timeouts, 5xx responses, malformed payloads,
    missing endpoint configuration, and open circuit breaker.
    """

    def __init__(self, detail: str = "") -> None:
        message = "Nodes catalog unavailable"
        if detail:
            message = f"{message}: {detail}"
        super().__init__(message)
        self.detail = detail


class NodeNotFoundError(CatalogError):
    """The requested node (or node version) does not exist in the catalog."""

    def __init__(self, node_id: str, version: str | None = None) -> None:
        self.node_id = node_id
        self.version = version
        suffix = f"@{version}" if version else ""
        super().__init__(f"Node '{node_id}{suffix}' not found in catalog")


# ---------------------------------------------------------------------------
# Definition views — attribute access for domain.validation.validate_connections
# ---------------------------------------------------------------------------


class ConnectionHandleView:
    """Attribute view over a single connection handle dict.

    A handle declares `kinds` (closed vocabulary) plus an optional `shape`;
    `types` is the derived mirror every validator here reads. The seeded catalog
    row carries the mirror too (``NodeConnection.model_dump`` writes it), so the
    raw value is honoured when present and derived when it is not — one rule, in
    the same order as ``nodes.domain.handles.derived_types``.
    """

    __slots__ = ("name", "kinds", "shape", "types", "required", "max_connections")

    def __init__(self, raw: dict[str, Any]) -> None:
        self.name: str = str(raw.get("name", ""))
        self.kinds: list[str] = [str(k) for k in (raw.get("kinds") or [])]
        shape = raw.get("shape")
        self.shape: str | None = str(shape) if shape else None
        seeded = raw.get("types")
        if seeded:
            self.types: list[str] = [str(t) for t in seeded]
        else:
            self.types = [*self.kinds, *([self.shape] if self.shape else [])]
        self.required: bool = bool(raw.get("required", True))
        self.max_connections: int = int(raw.get("max_connections", -1))


class OutputTemplateView:
    """Attribute view over a dynamic-output ``output_template`` dict.

    The catalog API serializes camelCase (``namePrefix``); seeded/local
    payloads may be snake_case — both are accepted.
    """

    __slots__ = ("name_prefix", "types")

    def __init__(self, raw: dict[str, Any]) -> None:
        self.name_prefix: str = str(raw.get("name_prefix") or raw.get("namePrefix") or "")
        types = raw.get("types") or ["any"]
        self.types: list[str] = [str(t) for t in types]


class DynamicOutputsView:
    """Attribute view over a node's ``dynamic_outputs`` spec.

    Shapes match what ``domain.validation._resolve_dynamic_output_handle``
    reads via ``getattr``: ``enabled``, ``static_outputs``, and
    ``output_template.name_prefix`` / ``.types``.
    """

    __slots__ = ("enabled", "static_outputs", "output_template")

    def __init__(self, raw: dict[str, Any]) -> None:
        self.enabled: bool = bool(raw.get("enabled", False))
        static = raw.get("static_outputs") or raw.get("staticOutputs") or []
        self.static_outputs: list[str] = [str(s) for s in static]
        template_raw = raw.get("output_template") or raw.get("outputTemplate")
        self.output_template: OutputTemplateView | None = (
            OutputTemplateView(template_raw) if isinstance(template_raw, dict) else None
        )


class NodeConnectionsView:
    """Attribute view over a node's ``connections`` dict.

    Carries the ``dynamic_outputs`` spec (camelCase ``dynamicOutputs`` on the
    wire) — without it, every dynamically-generated handle (e.g. a
    conditional-branch's ``branch_*`` outputs) failed save/validate with
    PIPE_011 because ``_resolve_dynamic_output_handle`` never saw the spec.
    """

    __slots__ = ("inputs", "outputs", "dynamic_outputs")

    def __init__(self, raw: dict[str, Any]) -> None:
        self.inputs: list[ConnectionHandleView] = [
            ConnectionHandleView(h) for h in (raw.get("inputs") or []) if isinstance(h, dict)
        ]
        self.outputs: list[ConnectionHandleView] = [
            ConnectionHandleView(h) for h in (raw.get("outputs") or []) if isinstance(h, dict)
        ]
        dyn_raw = raw.get("dynamic_outputs") or raw.get("dynamicOutputs")
        self.dynamic_outputs: DynamicOutputsView | None = (
            DynamicOutputsView(dyn_raw) if isinstance(dyn_raw, dict) else None
        )


class CatalogNodeDefinition(dict):
    """Node definition resolved from the catalog.

    A plain dict (snake_case keys straight from the catalog payload) that
    additionally exposes a ``connections`` attribute so
    ``domain.validation.validate_connections`` can perform handle-level
    validation via ``getattr``.
    """

    connections: NodeConnectionsView | None

    def __init__(self, raw: dict[str, Any]) -> None:
        super().__init__(raw)
        conn_raw = raw.get("connections")
        self.connections = (
            NodeConnectionsView(conn_raw) if isinstance(conn_raw, dict) and conn_raw else None
        )


# ---------------------------------------------------------------------------
# SigV4 signing
# ---------------------------------------------------------------------------


#: The service id this caller acts as. The authorizer identifies the caller from
#: the signed identity proof (its IAM role) and accepts this id only if that role
#: is bound to it → the seeded ``SERVICE#pipelines-api`` identity (whose
#: allowedActions include ``nodes:read``, the capability GET /nodes/* requires).
#: Must match the registry key in ``infra/stacks/api_stack.py::_seed_service_registry``.
_SOURCE_SERVICE = "pipelines-api"


def _current_tenant_id() -> str:
    """Tenant of the in-flight request, or ``""`` outside a request context.

    Read defensively: this client is also reachable from worker code where no
    request context has been populated, and a missing context must not raise
    here — the authorizer is the thing that decides, and it fails closed.
    """
    try:
        from shared_utilities import get_current_context  # noqa: PLC0415 — test seam

        return (get_current_context().tenant_id or "").strip()
    except Exception:  # noqa: BLE001 — absence of a context is not an error here
        return ""


def _signed_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: str | None = None,
    timeout: float = _DEFAULT_TIMEOUT_SECONDS,
    region: str | None = None,
    tenant_id: str | None = None,
) -> requests.Response:
    """Send an IAM SigV4-signed request and return the raw response.

    Two headers must be part of the SigV4 signed set, so both are applied
    BEFORE ``add_auth``:

    * ``X-Source-Service`` names this caller so the shared custom authorizer can
      resolve it to its ``SERVICE#pipelines-api`` identity and grant the
      configured ``nodes:read`` capability (execute-api:Invoke is the
      network gate; capability scoping is enforced on top).
    * ``X-Tenant-ID`` scopes the service principal to the caller's tenant. The
      authorizer's IAM strategy **requires** it and denies the call outright
      when it is absent — it no longer defaults an omitted tenant to the
      reserved ``system`` partition. Without this header every node-catalog read
      returns 403, which this client translates into
      :class:`CatalogUnavailableError` and the route surfaces as a 503
      ``nodes-catalog`` — a failure that looks like catalog downtime but is
      really a missing header.

    Raises ``requests.RequestException`` on network/timeout failures so the
    caller can translate into :class:`CatalogUnavailableError` (fail closed).
    """
    region = region or os.environ.get("AWS_REGION", "us-east-1")
    request_headers = dict(headers or {})
    request_headers.setdefault("X-Source-Service", _SOURCE_SERVICE)

    resolved_tenant = (tenant_id or "").strip() or _current_tenant_id()
    if resolved_tenant:
        request_headers.setdefault("X-Tenant-ID", resolved_tenant)
    else:
        # The authorizer will deny this. Say so here, where the cause is
        # visible, rather than letting it read as catalog unavailability.
        logger.error(
            "No tenant available for the nodes-catalog call — the authorizer "
            "requires X-Tenant-ID and will deny it",
            extra={"url": url, "source_service": _SOURCE_SERVICE},
        )

    session = botocore.session.Session()
    credentials = session.get_credentials()
    aws_request = AWSRequest(method=method, url=url, data=body, headers=request_headers)
    sign_platform_request(aws_request, credentials=credentials, region=region)
    return requests.request(
        method,
        url,
        headers=dict(aws_request.headers),
        data=body,
        timeout=timeout,
    )


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------


class NodesCatalogClient:
    """SigV4-authenticated client for the Nodes Service catalog API.

    Wraps every call in a shared :class:`CircuitBreaker` so a flapping
    catalog trips fast instead of burning the caller's Lambda timeout.

    Args:
        endpoint: Base URL of the Nodes Service (e.g. the shared API
            Gateway root including stage). Defaults to the
            ``PLATFORM_API_BASE_URL`` environment variable.
        timeout_seconds: Per-request timeout.
        breaker: Injected circuit breaker (test seam). Defaults to a
            breaker with a threshold of 3 consecutive failures.
    """

    def __init__(
        self,
        endpoint: str | None = None,
        *,
        timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
        breaker: CircuitBreaker | None = None,
    ) -> None:
        self._endpoint = (endpoint or "").rstrip("/") or (
            get_base_url() if base_url_configured() else ""
        )
        self._timeout = timeout_seconds
        self._breaker = breaker or CircuitBreaker(
            "nodes-catalog",
            CircuitBreakerConfig(failure_threshold=3, recovery_timeout_seconds=30),
        )

    # -- public API ---------------------------------------------------------

    def list_nodes(self, *, category: str | None = None) -> list[dict[str, Any]]:
        """Return node summaries from ``GET /nodes``.

        Raises:
            CatalogUnavailableError: When the catalog cannot be reached.
        """
        path = "/nodes"
        if category:
            path = f"{path}?category={category}"
        payload = self._get_json(path)
        data = payload.get("data", payload)
        if isinstance(data, dict):
            items = data.get("items", [])
        elif isinstance(data, list):
            items = data
        else:
            items = []
        return [item for item in items if isinstance(item, dict)]

    def get_node(self, node_id: str, version: str | None = None) -> dict[str, Any]:
        """Return the full node-version record for ``node_id``.

        Fetches ``GET /nodes/{nodeId}`` (latest version) or
        ``GET /nodes/{nodeId}/versions/{version}`` when a version is pinned.

        Raises:
            NodeNotFoundError: When the node or version does not exist.
            CatalogUnavailableError: When the catalog cannot be reached.
        """
        path = f"/nodes/{node_id}/versions/{version}" if version else f"/nodes/{node_id}"
        payload = self._get_json(path, node_id=node_id, version=version)
        data = payload.get("data", payload)
        if not isinstance(data, dict):
            raise CatalogUnavailableError(f"malformed catalog response for node '{node_id}'")
        # The API boundary emits camelCase; normalize back to the snake_case
        # shape the rest of the pipelines backend consumes.
        normalized = to_snake_case_dict(data)
        # Except the config schema: it is a JSON Schema whose KEYS are data — setting
        # names (`maxTokens`) and schema keywords (`minLength`). Snake-casing it made
        # no setting match its property and every keyword unknown, so the settings
        # check (PIPE_035) passed everything. Kept exactly as the catalog sent it.
        raw_schema = data.get("configSchema", data.get("config_schema"))
        if isinstance(raw_schema, dict):
            normalized["config_schema"] = raw_schema
        # And the parameters: an object-valued `default` is data
        # (`{"providerModelId": …}`), and a condition reads it by its own keys. Readers
        # take a parameter key in either casing (`appliesWhen` / `applies_when`).
        raw_parameters = data.get("parameters")
        if isinstance(raw_parameters, list):
            normalized["parameters"] = raw_parameters
        # Authored text in every locale: the pipelines service never reads it.
        normalized.pop("translations", None)
        normalized.pop("readme_translations", None)
        return normalized

    def list_versions(self, node_id: str, *, include_deprecated: bool = False) -> list[str]:
        """Versions of ``node_id`` a new pipeline may resolve to (``GET /nodes/{nodeId}/versions``).

        Deprecated versions are excluded by default: deprecation is the one
        per-version operator knob, and it means "start nothing new on this". A
        pipeline already pinned to a deprecated version keeps running; range
        resolution at import simply never chooses one.

        Raises :class:`NodeNotFoundError` for an unknown node id so the caller can
        report PIPE_014 rather than an empty range.
        """
        path = f"/nodes/{node_id}/versions"
        payload = self._get_json(path, node_id=node_id)
        items = payload.get("data", payload) if isinstance(payload, dict) else payload
        if isinstance(items, dict):
            items = items.get("items") or items.get("versions") or []
        return [
            str(v.get("version"))
            for v in items
            if isinstance(v, dict)
            and v.get("version")
            and (include_deprecated or not v.get("deprecated"))
        ]

    def validate_node_exists(self, node_id: str, version: str | None = None) -> bool:
        """Return ``True`` iff the node (and version, when given) exists.

        Missing nodes return ``False``; an unreachable catalog still raises
        :class:`CatalogUnavailableError` — absence of proof is not proof of
        absence (fail closed).
        """
        try:
            self.get_node(node_id, version)
        except NodeNotFoundError:
            return False
        return True

    # -- internals ----------------------------------------------------------

    def _get_json(
        self,
        path: str,
        *,
        node_id: str = "",
        version: str | None = None,
    ) -> dict[str, Any]:
        """GET ``path`` through the circuit breaker; return parsed JSON body."""
        if not self._endpoint:
            raise CatalogUnavailableError(f"{_ENDPOINT_ENV} is not configured")

        url = f"{self._endpoint}{path}"

        try:
            response = self._breaker.call(
                _signed_request,
                "GET",
                url,
                timeout=self._timeout,
            )
        except CircuitBreakerOpenError as exc:
            raise CatalogUnavailableError("circuit breaker open") from exc
        except requests.RequestException as exc:
            logger.warning(
                "Nodes catalog request failed",
                extra={"path": path, "error": str(exc)},
            )
            raise CatalogUnavailableError(str(exc)) from exc

        if response.status_code == 404:
            raise NodeNotFoundError(node_id or path, version)
        if response.status_code >= 500:
            raise CatalogUnavailableError(f"HTTP {response.status_code} from catalog")
        if response.status_code != 200:
            # 4xx other than 404 (auth misconfig, throttling, ...) — fail closed.
            raise CatalogUnavailableError(f"HTTP {response.status_code} from catalog")

        try:
            payload = json.loads(response.text)
        except ValueError as exc:
            raise CatalogUnavailableError("catalog returned malformed JSON") from exc

        if not isinstance(payload, dict):
            raise CatalogUnavailableError("catalog returned unexpected payload shape")
        return payload


# ---------------------------------------------------------------------------
# Design-time resolution helper
# ---------------------------------------------------------------------------


def resolve_definitions_for_validation(
    node_types: set[str],
    node_versions: dict[str, str] | None = None,
    *,
    client: NodesCatalogClient | None = None,
) -> tuple[dict[str, CatalogNodeDefinition], set[str]]:
    """Resolve node definitions from the catalog for save/validate/canvas.

    Returns ``(definitions, known_node_types)`` where ``definitions`` maps
    ``node_type -> CatalogNodeDefinition`` (handle-level validation input)
    and ``known_node_types`` is the subset of ``node_types`` the catalog
    recognizes (PIPE_014 input).

    Unknown node types are simply absent from both structures — the domain
    layer turns that into a validation error. An UNREACHABLE catalog raises
    :class:`CatalogUnavailableError` so callers fail closed.
    """
    catalog = client or get_catalog_client()
    node_versions = node_versions or {}

    definitions: dict[str, CatalogNodeDefinition] = {}
    known: set[str] = set()
    for node_type in sorted(node_types):
        try:
            raw = catalog.get_node(node_type, node_versions.get(node_type))
        except NodeNotFoundError:
            continue
        definitions[node_type] = CatalogNodeDefinition(raw)
        known.add(node_type)
    return definitions, known


# ---------------------------------------------------------------------------
# Module-level singleton (warm-container reuse)
# ---------------------------------------------------------------------------

_client: NodesCatalogClient | None = None


def get_catalog_client() -> NodesCatalogClient:
    """Return the per-container :class:`NodesCatalogClient` singleton."""
    global _client
    if _client is None:
        _client = NodesCatalogClient()
    return _client


def reset_catalog_client() -> None:
    """Reset the singleton (test isolation)."""
    global _client
    _client = None
