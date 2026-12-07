"""GET /me/assistant-context — who the assistant is acting as, in a few lines.

The ``get_context`` MCP tool. Built for a model reading it, not a profile page: the
acting user's id and display name, the active tenant, team names, and a summary of what
the user may do, with no e-mail address, no Cognito call and no account metadata.

Served by the Users Lambda with the other identity routes on ``/me``: the display name
is a Users fact and the tenant name comes from the tenants display route, neither of
which the Me (preferences) service reads.

Through the AgentCore Gateway the request arrives as the ``agents-runtime`` service with
the human propagated by the interceptor, so ``ctx.user_id`` is the human and
``ctx.permissions`` is the ceiling intersected with the human's own permissions; what is
reported here is exactly what the assistant can do on this user's behalf.

OpenAI's multi-account support reads the same tool as the connection's profile
(``_meta["openai/profile"]`` in the Gateway spec), which needs a stable opaque ``id``: the
Cognito ``sub`` is that.

"""

from __future__ import annotations

import os

from aws_lambda_powertools.metrics import MetricUnit
from handler import app, tracer
from infra.self_service_repository import SelfServiceRepository
from me_models import AssistantContextResponse

from shared_utilities import get_current_context, json_response
from shared_utilities.request_context import require_tenant_id

#: Capability families the summary reports, in display order. Each is "any permission
#: whose resource part is this", so ``assets:update`` and ``assets.comments:write`` both
#: count toward ``assets``.
_FAMILIES = ("search", "assets", "collections", "entities", "pipelines", "models", "reviews")

_TABLE_NAME = os.environ.get("USERS_TABLE_NAME", "")
_repository: SelfServiceRepository | None = None


def _repo() -> SelfServiceRepository:
    global _repository
    if _repository is None:
        _repository = SelfServiceRepository(_TABLE_NAME)
    return _repository


def summarize_permissions(permissions: list[str]) -> dict[str, list[str]]:
    """``{family: sorted actions}`` for the families in :data:`_FAMILIES`.

    A wildcard permission (``*:*`` or ``assets:*``) reports as ``["*"]`` for the families
    it covers, so the model learns "everything" rather than a guessed list. Sub-resources
    keep their name (``assets.comments:write`` → ``comments:write`` under ``assets``).
    """
    out: dict[str, set[str]] = {}
    for perm in permissions:
        resource, _, action = perm.partition(":")
        if not action:
            continue
        family, _, sub = resource.partition(".")
        if resource == "*":
            for fam in _FAMILIES:
                out.setdefault(fam, set()).add("*")
            continue
        if family in _FAMILIES:
            # A sub-resource keeps its name: ``assets.comments:write`` → ``comments:write``,
            # which is a different right from ``assets:write``.
            out.setdefault(family, set()).add(f"{sub}:{action}" if sub else action)
    return {fam: (["*"] if "*" in acts else sorted(acts)) for fam, acts in out.items()}


@app.get("/me/assistant-context")
@tracer.capture_method
def get_assistant_context():
    ctx = get_current_context()
    tenant_id = require_tenant_id(ctx)

    from handler import logger, metrics

    logger.info("Getting assistant context", extra={"user_id": ctx.user_id, "tenant_id": tenant_id})
    metrics.add_metric(name="GetAssistantContext", unit=MetricUnit.Count, value=1)

    repo = _repo()
    profile = repo.get_profile(tenant_id, ctx.user_id) or {}
    tenant = repo.get_tenant(tenant_id)
    # No e-mail, not even its local part: the assistant gets a name only when the user set one.
    display_name = profile.get("display_name") or ""

    response = AssistantContextResponse(
        id=ctx.user_id,
        name=display_name or None,
        tenantId=tenant_id,
        tenantName=tenant.get("name") if isinstance(tenant, dict) else None,
        teams=sorted(ctx.teams),
        can=summarize_permissions(list(ctx.permissions)),
    )
    return json_response(response)
