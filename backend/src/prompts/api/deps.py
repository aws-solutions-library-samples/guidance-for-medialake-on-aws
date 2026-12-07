"""Per-request dependency wiring for the Prompt Service routes.

Reads table names and service endpoints from the environment (fail-fast at
import) and constructs tenant-scoped service/repository instances.

"""

from __future__ import annotations

import os
from typing import Any

from domain.services import PromptService
from domain.validation import DEFAULT_MAX_PASS_COUNT
from infra.executions_repository import ExecutionsRepository
from infra.pipelines_gateway import PipelinesGateway
from infra.repositories import PromptRepository
from infra.schema_gateway import SchemaGateway

from shared_utilities.exceptions import ForbiddenError

PROMPTS_TABLE_NAME = os.environ["PROMPTS_TABLE_NAME"]
PROMPT_EXECUTIONS_TABLE_NAME = os.environ.get("PROMPT_EXECUTIONS_TABLE_NAME", "")


def _max_pass_count() -> int:
    """Cost-gate threshold from the environment.

    A malformed or non-positive value falls back to the domain default rather
    than raising: a typo in a deployment variable must not disable prompt
    publishing, and a threshold of 0 would reject every output contract.
    """
    raw = os.environ.get("MAX_PROMPT_PASS_COUNT", "")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_MAX_PASS_COUNT
    return value if value > 0 else DEFAULT_MAX_PASS_COUNT


MAX_PASS_COUNT = _max_pass_count()


def require_permission(ctx: Any, permission: str) -> None:
    """Route-level RBAC check (defense-in-depth behind the custom authorizer).

    Admins bypass. When the request context carries no permission claims (the
    authorizer already enforced access), the check is permissive — it never
    fabricates a 403 from missing claims.
    """
    if getattr(ctx, "is_admin", False):
        return
    raw = getattr(ctx, "permissions", None)
    if not raw:
        return
    if isinstance(raw, str):
        granted = {p.strip() for p in raw.split(",") if p.strip()}
    else:
        granted = {str(p) for p in raw}
    if permission not in granted:
        raise ForbiddenError(f"Missing required permission: {permission}")


def create_service(tenant_id: str) -> PromptService:
    """Build a tenant-scoped :class:`PromptService` with its gateways."""
    repository = PromptRepository(PROMPTS_TABLE_NAME, tenant_id)
    return PromptService(
        repository,
        schema_gateway=SchemaGateway(),
        pipelines_gateway=PipelinesGateway(),
        max_pass_count=MAX_PASS_COUNT,
    )


def create_executions_repo() -> ExecutionsRepository:
    """Build the executions repository for the usage read path."""
    return ExecutionsRepository(PROMPT_EXECUTIONS_TABLE_NAME)
