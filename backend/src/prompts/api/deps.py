"""Per-request dependency wiring for the Prompt Service routes.

Reads table names and service endpoints from the environment (fail-fast at
import) and constructs tenant-scoped service/repository instances.

"""

from __future__ import annotations

import os
from typing import Any

from domain.services import PromptService
from domain.validation import DEFAULT_MAX_PASS_COUNT
from infra.event_outbox import OutboxPublisher
from infra.executions_repository import ExecutionsRepository
from infra.flags_gateway import FlagsGateway
from infra.repositories import PromptRepository
from infra.schema_gateway import SchemaGateway

from shared_utilities.exceptions import ForbiddenError, UnauthorizedError

PROMPTS_TABLE_NAME = os.environ["PROMPTS_TABLE_NAME"]
PROMPT_EXECUTIONS_TABLE_NAME = os.environ.get("PROMPT_EXECUTIONS_TABLE_NAME", "")

#: The service principal of the Templates destination: the only caller whose
#: publish may carry an explicit ``version``.
TEMPLATES_PRINCIPAL = os.environ.get("TEMPLATES_SERVICE_PRINCIPAL", "templates-service")


def _max_pass_count() -> int:
    """Pass ceiling from the environment; a malformed value falls back to the default."""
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


def is_person(ctx: Any) -> bool:
    """Whether a human stands behind the request: a user token, or a signed service
    call carrying ``X-On-Behalf-Of-User`` (the authorizer puts that person in ``user_id``)."""
    return bool(getattr(ctx, "user_id", ""))


def require_person(ctx: Any, what: str) -> None:
    """Refuse a service call that names no person where the spec requires one."""
    if not is_person(ctx):
        raise UnauthorizedError(f"{what} must be made by a person or on a person's behalf")


def is_templates_destination(ctx: Any) -> bool:
    return bool(getattr(ctx, "is_service", False)) and (
        getattr(ctx, "principal_id", "") == TEMPLATES_PRINCIPAL
        or getattr(ctx, "acting_service", "") == TEMPLATES_PRINCIPAL
    )


def create_service(tenant_id: str) -> PromptService:
    """Build a tenant-scoped :class:`PromptService` with its gateways."""
    repository = PromptRepository(PROMPTS_TABLE_NAME, tenant_id)
    return PromptService(
        repository,
        schema_gateway=SchemaGateway(),
        flag_reader=FlagsGateway(tenant_id).is_enabled,
        event_publisher=OutboxPublisher().publish,
        max_pass_count=MAX_PASS_COUNT,
    )


def create_executions_repo() -> ExecutionsRepository:
    """Build the executions repository for the usage and executions routes."""
    return ExecutionsRepository(PROMPT_EXECUTIONS_TABLE_NAME)
