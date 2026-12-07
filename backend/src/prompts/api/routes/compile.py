"""Compile route — resolve alias/version fresh and render a published version to IR.

The Models Service's only entry point into the Prompt Service. What comes back is
the provider-agnostic IR plus the derived capability requirements, output
contract, and tool definitions — never a provider payload. Destination selection,
IR→wire translation, and the capability/integration gates belong on the other
side of this boundary.

"""

from aws_lambda_powertools import Logger
from deps import create_service, require_permission
from handler import app, tracer

from models import CompileRequest, CompileResponse
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import UnauthorizedError

logger = Logger(child=True)

# Sentinels meaning "no real tenant": ``system`` is the reserved platform
# partition and ``""`` is the empty/unresolved case. ``default`` is intentionally NOT here: it is a
# real, addressable tenant (the single-tenant deployment stores data under
# ``TENANT#default``), so a service call that explicitly targets ``default`` must
# be honoured, not rejected as tenant-less.
_UNRESOLVED_TENANTS = {"", "system"}


def _require_tenant(ctx) -> None:
    """Reject a tenant-less service call rather than resolving the wrong tenant.

    Service callers (IAM SigV4) MUST send ``X-Tenant-ID``, and the authorizer
    rejects a service call without one. A request that still resolves to an empty
    or ``system`` tenant is rejected here rather than defaulted on a tenant-scoped
    route. An explicit real tenant
    (including ``default``) is accepted.
    """
    if not ctx.tenant_id or ctx.tenant_id in _UNRESOLVED_TENANTS:
        raise UnauthorizedError("X-Tenant-ID is required for this request")


@app.post("/prompts/<prompt_ref>/compile")
@tracer.capture_method
def compile_prompt(prompt_ref: str):
    """``prompt_ref`` is a prompt id or a slug — see ``PromptService.resolve_prompt_id``.

    This is the reference surface a workflow binding lands on: the Models Service
    forwards a node's ``prompt.promptId`` verbatim into this path, so a template
    that binds ``product-shot-description`` compiles here without anything between
    the node and this route needing to know which form it was given.
    """
    ctx = get_current_context()
    require_permission(ctx, "prompts:execute")
    _require_tenant(ctx)
    body = parse_request_body(app, CompileRequest)
    service = create_service(ctx.tenant_id)
    result = service.compile(
        service.resolve_prompt_id(prompt_ref),
        alias=body.alias,
        version=body.version,
        slot_values=body.slots,
        history=[turn.model_dump() for turn in body.history],
        requested_by=ctx.user_id,
    )
    return json_response(CompileResponse.from_domain(result))
