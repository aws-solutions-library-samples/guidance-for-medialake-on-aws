"""Builds ToolRegistryService for a tenant, for the routes and the worker."""

from __future__ import annotations

import os
import socket
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def resolve(host: str) -> list[str]:
    """Every address the host resolves to (the before-and-after check)."""
    from domain.tools_registry import ResolveFailed

    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError) as exc:
        # gaierror is an OSError; in Lambda a name with no record can also
        # raise a plain OSError (EBUSY). Either way the host does not resolve.
        raise ResolveFailed(host) from exc
    return sorted({str(info[4][0]) for info in infos})


def _policy(table_name: str) -> Any:
    from domain.policy import PolicyService
    from infra.fabric_repositories import PolicyRepository

    return PolicyService(PolicyRepository(table_name), clock=_now, models=None)


def approval_defaults(tenant_id: str, table_name: str) -> dict[str, str]:
    defaults = _policy(table_name).get_effective_policy(tenant_id).server_approval_defaults
    return {k: getattr(v, "value", v) for k, v in defaults.items()}


def build(
    tenant_id: str,
    table_name: str,
    *,
    owner_kind_allowed: Callable[[str, str], bool] | None = None,
    team_admin: Callable[[str, str], bool] | None = None,
    clock: Callable[[], str] = _now,
) -> tuple[Any, Any]:
    from domain.tools_registry import ToolRegistryService
    from infra.fabric_repositories import McpServerRepository

    repo = McpServerRepository(table_name, tenant_id=tenant_id)
    policy = _policy(table_name)
    service = ToolRegistryService(
        repo,
        clock=clock,
        resolve=resolve,
        owner_kind_allowed=owner_kind_allowed
        or (lambda owner, kind: policy.owner_kind_allowed(tenant_id, owner, kind)),
        approval_defaults=approval_defaults(tenant_id, table_name),
        # Only register and retire ask; the worker does neither.
        team_admin=team_admin or (lambda _team, _user: False),
        ids=lambda: uuid.uuid4().hex[:12],
        resource_prefix=os.environ.get("RESOURCE_PREFIX", "medialake"),
        environment=os.environ.get("ENVIRONMENT", "dev"),
    )
    return repo, service
