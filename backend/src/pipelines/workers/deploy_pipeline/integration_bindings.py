"""Deploy-time binding of node ``integration_reference`` fields to tenant secrets.

For every node field of type ``integration_reference`` that a user bound to an
integration, the deploy step:

1. **resolves** the integration through the Integration Service
   (``POST /integrations/{id}/resolve``) — its secret ARN, status, auth method and
   provider. Never its value;
2. **checks** it: the ARN is under THIS tenant's secret path, the provider and auth
   method are ones the field accepts, the integration is classified for this node
   type when it says which node types may use it, the node runs where the middleware
   can read it (a Python Lambda), and the node's bindings fit in its environment and
   the role's policy budget;

Where the credential may go (the binding's hosts):

* the manifest field declares ``hosts`` — those, narrowed to the integration's own
  ``allowed_hosts`` when it has any (refused when none of them is allowed);
* the field says ``credential_scope: node_type`` (a node whose host is the pipeline
  author's choice, like ``http-request``) — the integration MUST list the node type,
  and the credential goes to the integration's ``allowed_hosts``, or to any host when
  it lists none (``anyHost``). The SSRF policy, same-origin redirects and the
  stray-secret check in ``ctx.external_http`` still apply;
* ``local_only`` — nowhere.
3. **injects** one environment variable, ``ML_NODE_INTEGRATIONS``, into that node's
   Lambda — ARNs and metadata only (the node middleware's ``ctx.credentials`` reads
   it);
4. **grants** read on exactly those ARNs, to that node's function alone: one
   statement per node in the role's inline ``PipelineIntegrationSecrets`` policy,
   conditioned on ``lambda:SourceFunctionArn`` and on the secret's ``tenant_id`` tag.

All of it happens before any resource is created, and every refusal is a
:class:`DeployError` — a deploy never completes with a dangling or over-broad
credential binding.

Rotation needs none of this to run again: the Integration Service rotates by writing
a new version of the same secret, so the ARN, the grant and the tag all still match.

"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

try:  # flat import (Lambda runtime / unit tests) vs package import (infra tooling)
    from _provision_lambdas_parallel import DeployError
except ImportError:  # pragma: no cover
    from ._provision_lambdas_parallel import DeployError

__all__ = [
    "ENV_VAR",
    "MAX_BINDINGS_PER_NODE",
    "NODE_TYPE_SCOPE",
    "POLICY_NAME",
    "ROLE_TENANT_TAG",
    "FieldSpec",
    "NodeBinding",
    "PipelineBindings",
    "build_policy",
    "extract_reference_id",
    "host_allowed",
    "integration_fields",
    "refuse_secret_placeholders",
    "resolve_bindings",
]

#: The node middleware reads this (``medialake_node_core.credentials.ENV_VAR``).
ENV_VAR = "ML_NODE_INTEGRATIONS"
#: The role's inline policy holding every node's secret grant.
POLICY_NAME = "PipelineIntegrationSecrets"
#: Role tag the permissions boundary compares against each secret's ``tenant_id`` tag.
#: Deliberately not ``TenantId``, which bucket policies already treat specially.
ROLE_TENANT_TAG = "IntegrationTenantId"

_FIELD_TYPE = "integration_reference"
_STAGE = "resolve_integrations"
_DEFAULT_AUTH_METHODS = ("api_key", "opaque")
#: What ``ctx.credentials`` can parse. Client-credentials OAuth is exchanged for a token
#: by the middleware (``medialake_node_core.oauth2``); the authorization-code flow needs
#: a user at a browser, which a pipeline step never has.
_NODE_AUTH_METHODS = frozenset({"api_key", "opaque", "basic_auth", "oauth2_client_credentials"})
#: Lambda's environment is capped at 4 KB in total, shared with the service env.
MAX_BINDINGS_PER_NODE = 8
_MAX_ENV_VALUE_CHARS = 2500
#: A role's inline policies share 10,240 characters; the execution policy takes
#: roughly half. Refused before IAM would, with a message that says why.
_MAX_POLICY_CHARS = 4500

_STATEMENT_SID_UNSAFE = re.compile(r"[^A-Za-z0-9]")


@dataclass(frozen=True)
class FieldSpec:
    """An ``integration_reference`` field as the node's manifest declares it."""

    name: str
    required: bool
    provider: str
    auth_methods: tuple[str, ...]
    hosts: tuple[str, ...]
    #: The credential never leaves the node (a signing key), so it has no hosts.
    local_only: bool = False
    #: ``node_type``: no manifest hosts; the integration must be classified for this
    #: node type and decides where the key may go (see module doc).
    credential_scope: str = ""


@dataclass(frozen=True)
class NodeBinding:
    """One bound field of one node, resolved. ARNs and ids only."""

    field: str
    integration_id: str
    secret_arn: str
    auth_method: str
    provider: str
    hosts: tuple[str, ...]
    #: Any host (a node-type-scoped field whose integration names none).
    any_host: bool = False

    def to_env(self) -> dict[str, Any]:
        env: dict[str, Any] = {
            "integrationId": self.integration_id,
            "secretArn": self.secret_arn,
            "authMethod": self.auth_method,
            "provider": self.provider,
            "hosts": list(self.hosts),
        }
        # Only when set, so every existing binding's environment (and the diff
        # engine's config hash) is unchanged.
        if self.any_host:
            env["anyHost"] = True
        return env


@dataclass
class PipelineBindings:
    """Every node's bindings for one deploy, keyed by node instance id."""

    by_instance: dict[str, list[NodeBinding]] = field(default_factory=dict)
    alias_by_instance: dict[str, str] = field(default_factory=dict)

    def env_for(self, instance_id: str) -> dict[str, str]:
        """``{ENV_VAR: json}`` for a bound node, ``{}`` for any other.

        An unbound node gets NO key at all, so its environment — and the diff
        engine's config hash — is exactly what it was before this feature existed.
        """
        bindings = self.by_instance.get(instance_id)
        if not bindings:
            return {}
        document = {b.field: b.to_env() for b in bindings}
        return {ENV_VAR: json.dumps(document, sort_keys=True, separators=(",", ":"))}

    def env_by_instance(self) -> dict[str, dict[str, str]]:
        return {iid: self.env_for(iid) for iid in self.by_instance}

    @property
    def secret_arns(self) -> list[str]:
        return sorted({b.secret_arn for bs in self.by_instance.values() for b in bs})

    def __bool__(self) -> bool:
        return any(self.by_instance.values())


def _str_tuple(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(str(v).strip() for v in value if str(v).strip())


def integration_fields(node_definition: dict[str, Any]) -> list[FieldSpec]:
    """The ``integration_reference`` fields a node definition declares."""
    specs: list[FieldSpec] = []
    for raw in node_definition.get("fields") or []:
        if not isinstance(raw, dict) or raw.get("type") != _FIELD_TYPE:
            continue
        name = str(raw.get("name") or "").strip()
        if not name:
            continue
        methods = _str_tuple(raw.get("auth_methods")) or _DEFAULT_AUTH_METHODS
        specs.append(
            FieldSpec(
                name=name,
                required=bool(raw.get("required")),
                provider=str(raw.get("provider") or "").strip(),
                auth_methods=methods,
                hosts=tuple(h.casefold() for h in _str_tuple(raw.get("hosts"))),
                local_only=bool(raw.get("local_only")),
                credential_scope=str(raw.get("credential_scope") or "").strip(),
            )
        )
    return specs


def extract_reference_id(value: Any) -> str:
    """The integration id a stored field value names.

    The canvas stores the bare id; a tagged dict (``{"integrationId": ...}``) is
    accepted too.
    """
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        return str(value.get("integrationId") or value.get("integration_id") or "").strip()
    return ""


def refuse_secret_placeholders(nodes: Iterable[Any]) -> None:
    """Refuse ``{{secrets.NAME}}`` in any node's configuration.

    Nothing can grant a node the named secret (it has no tenant scoping and no
    binding), so such a pipeline would deploy and then fail at run time. The way to
    give a node a key is an ``integration_reference`` field.
    """
    for node in nodes:
        config = getattr(node, "configuration", None) or {}
        if "{{secrets." in json.dumps(config, default=str):
            raise DeployError(
                "SECRET_PLACEHOLDER_UNSUPPORTED",
                _STAGE,
                f"Node '{node.alias}' uses a {{{{secrets.*}}}} placeholder, which pipelines "
                "cannot grant. Store the key as an integration and choose it in the "
                "node's integration field instead.",
            )


def _secret_path_marker(resource_prefix: str, environment: str, tenant_id: str) -> str:
    return f":secret:{resource_prefix}-{environment}/{tenant_id}/integration/"


#: ``credential_scope`` value: the integration, not the manifest, says where it may go.
NODE_TYPE_SCOPE = "node_type"


def host_allowed(host: str, pattern: str) -> bool:
    """``host`` matches ``pattern``: equal, or under a ``*.domain`` pattern (not the apex)."""
    host, pattern = host.casefold(), pattern.casefold()
    if pattern.startswith("*."):
        return host.endswith(pattern[1:]) and host != pattern[2:]
    return host == pattern


def _effective_hosts(spec: FieldSpec, allowed: tuple[str, ...]) -> tuple[tuple[str, ...], bool]:
    """``(hosts, any_host)`` for a resolved binding. See the module doc."""
    if spec.local_only:
        return (), False
    if spec.hosts:
        if not allowed:
            return spec.hosts, False
        return tuple(h for h in spec.hosts if any(host_allowed(h, p) for p in allowed)), False
    # Node-type scope: the integration decides; none listed means any host.
    return tuple(allowed), not allowed


def resolve_bindings(
    nodes: Iterable[Any],
    node_definitions: dict[str, dict[str, Any]],
    tenant_id: str,
    *,
    resource_prefix: str,
    environment: str,
    gateway: Any = None,
) -> PipelineBindings:
    """Resolve and check every bound ``integration_reference`` field. See module doc."""
    pending: list[tuple[Any, FieldSpec, str]] = []
    for node in nodes:
        definition = node_definitions.get(node.node_type) or {}
        specs = integration_fields(definition)
        if not specs:
            continue
        config = node.configuration or {}
        bound: list[tuple[FieldSpec, str]] = []
        for spec in specs:
            raw_value = config.get(spec.name)
            integration_id = extract_reference_id(raw_value)
            if not integration_id:
                if spec.required:
                    raise DeployError(
                        "INTEGRATION_NOT_CONFIGURED",
                        _STAGE,
                        f"Node '{node.alias}' needs an integration in '{spec.name}' — "
                        "choose one in the node's settings.",
                    )
                continue
            if "{{" in integration_id:
                raise DeployError(
                    "INTEGRATION_REFERENCE_INVALID",
                    _STAGE,
                    f"Node '{node.alias}' field '{spec.name}' must name an integration "
                    "directly; a variable cannot be resolved to a credential at deploy.",
                )
            if not spec.hosts and not spec.local_only and spec.credential_scope != NODE_TYPE_SCOPE:
                # A credential with nowhere to go is a manifest mistake — unless the
                # manifest says the node consumes it locally (``local_only``: a signing
                # key). Such a binding still has no hosts, so ``ctx.credentials`` can
                # never attach it to a request; the node reads the value itself.
                raise DeployError(
                    "INTEGRATION_REFERENCE_INVALID",
                    _STAGE,
                    f"Node type '{node.node_type}' declares '{spec.name}' without 'hosts', "
                    "so there is nowhere its credential may be sent.",
                )
            bound.append((spec, integration_id))
        if not bound:
            continue
        runtime = str(definition.get("runtime") or "python3.13")
        pattern = str(definition.get("execution_pattern") or "lambda")
        # Both the Python and the JS middleware read the binding (credentials /
        # credentials.ts). Only the runtimes and tier below are wired: other
        # runtimes have no credential store, and the ECS tier receives no
        # ML_NODE_INTEGRATIONS environment variable.
        if not runtime.startswith(("python", "nodejs")) or pattern == "ecs_fargate":
            raise DeployError(
                "INTEGRATION_UNSUPPORTED_RUNTIME",
                _STAGE,
                f"Node '{node.alias}' binds an integration, which is supported only for "
                f"Python and Node.js Lambda nodes (this one is {runtime} / {pattern}).",
            )
        if len(bound) > MAX_BINDINGS_PER_NODE:
            raise DeployError(
                "INTEGRATION_POLICY_TOO_LARGE",
                _STAGE,
                f"Node '{node.alias}' binds {len(bound)} integrations; the limit is "
                f"{MAX_BINDINGS_PER_NODE}.",
            )
        pending.extend((node, spec, iid) for spec, iid in bound)

    result = PipelineBindings()
    if not pending:
        return result

    from infra.integrations_gateway import (  # noqa: PLC0415 — only when a node binds one
        IntegrationResolutionError,
        get_integrations_gateway,
    )

    gateway = gateway or get_integrations_gateway()
    marker = _secret_path_marker(resource_prefix, environment, tenant_id)
    resolved: dict[str, Any] = {}
    for node, spec, integration_id in pending:
        if integration_id not in resolved:
            try:
                resolved[integration_id] = gateway.resolve(tenant_id, integration_id)
            except IntegrationResolutionError as exc:
                raise DeployError(
                    exc.code,
                    _STAGE,
                    f"Node '{node.alias}' field '{spec.name}': {exc}",
                ) from exc
        found = resolved[integration_id]
        where = f"Node '{node.alias}' field '{spec.name}' (integration '{integration_id}')"
        if marker not in found.secret_arn:
            raise DeployError(
                "INTEGRATION_TENANT_MISMATCH",
                _STAGE,
                f"{where} does not resolve to a secret of this tenant.",
            )
        if spec.provider and found.provider and spec.provider != found.provider:
            raise DeployError(
                "INTEGRATION_PROVIDER_MISMATCH",
                _STAGE,
                f"{where} is a '{found.provider}' integration; this field needs '{spec.provider}'.",
            )
        method = found.auth_method or "api_key"
        if method not in spec.auth_methods or method not in _NODE_AUTH_METHODS:
            raise DeployError(
                "INTEGRATION_AUTH_METHOD_UNSUPPORTED",
                _STAGE,
                f"{where} uses auth method '{method}'; this field accepts "
                f"{sorted(set(spec.auth_methods) & _NODE_AUTH_METHODS)}.",
            )
        classified = tuple(getattr(found, "node_types", ()) or ())
        if spec.credential_scope == NODE_TYPE_SCOPE and node.node_type not in classified:
            raise DeployError(
                "INTEGRATION_NOT_FOR_NODE_TYPE",
                _STAGE,
                f"{where} is not classified for '{node.node_type}' nodes. Add "
                f"'{node.node_type}' to the integration's node types to let this node use it.",
            )
        if classified and node.node_type not in classified:
            raise DeployError(
                "INTEGRATION_NOT_FOR_NODE_TYPE",
                _STAGE,
                f"{where} may be used only by {sorted(classified)} nodes, not '{node.node_type}'.",
            )
        hosts, any_host = _effective_hosts(spec, tuple(getattr(found, "allowed_hosts", ()) or ()))
        if spec.hosts and not hosts:
            raise DeployError(
                "INTEGRATION_HOSTS_DISJOINT",
                _STAGE,
                f"{where} may be sent only to {sorted(found.allowed_hosts)}, and this node "
                f"sends it to {sorted(spec.hosts)}; none of those is allowed.",
            )
        result.by_instance.setdefault(node.instance_id, []).append(
            NodeBinding(
                field=spec.name,
                integration_id=integration_id,
                secret_arn=found.secret_arn,
                auth_method=method,
                provider=found.provider or spec.provider,
                hosts=hosts,
                any_host=any_host,
            )
        )
        result.alias_by_instance[node.instance_id] = node.alias

    for instance_id in result.by_instance:
        value = result.env_for(instance_id).get(ENV_VAR, "")
        if len(value) > _MAX_ENV_VALUE_CHARS:
            raise DeployError(
                "INTEGRATION_POLICY_TOO_LARGE",
                _STAGE,
                f"Node '{result.alias_by_instance[instance_id]}' binds more integration "
                "data than fits in a Lambda environment.",
            )
    return result


def build_policy(
    bindings: PipelineBindings,
    *,
    tenant_id: str,
    function_arn_for: Callable[[str], str],
) -> dict[str, Any] | None:
    """The role's ``PipelineIntegrationSecrets`` document, or ``None`` when nothing is bound.

    ``function_arn_for(alias)`` is the node's UNQUALIFIED function ARN — the value
    ``lambda:SourceFunctionArn`` carries for requests made by that function's code,
    whichever version runs.
    """
    statements: list[dict[str, Any]] = []
    for instance_id in sorted(bindings.by_instance):
        node_bindings = bindings.by_instance[instance_id]
        if not node_bindings:
            continue
        alias = bindings.alias_by_instance.get(instance_id, instance_id)
        sid = "Node" + (_STATEMENT_SID_UNSAFE.sub("", alias) or "X")[:48] + str(len(statements))
        statements.append(
            {
                "Sid": sid,
                "Effect": "Allow",
                "Action": "secretsmanager:GetSecretValue",
                "Resource": sorted({b.secret_arn for b in node_bindings}),
                "Condition": {
                    "ArnEquals": {"lambda:SourceFunctionArn": function_arn_for(alias)},
                    "StringEquals": {"secretsmanager:ResourceTag/tenant_id": tenant_id},
                },
            }
        )
    if not statements:
        return None
    policy = {"Version": "2012-10-17", "Statement": statements}
    if len(json.dumps(policy, separators=(",", ":"))) > _MAX_POLICY_CHARS:
        raise DeployError(
            "INTEGRATION_POLICY_TOO_LARGE",
            "grant_integrations",
            f"The pipeline binds {len(bindings.secret_arns)} integration secrets across "
            f"{len(statements)} nodes, more than one role's policy can grant.",
        )
    return policy
