"""Compile route — resolve the reference fresh and render a version into IR.

The Models Service's entry point into the Prompt Service. What comes back is the
provider-agnostic IR plus the derived ``needs``, output and settings — never a
provider payload. Destination selection, IR→wire translation and the fit check
belong on the other side of this boundary.

Three shapes of request: a **version/label/range** of a published prompt (any
caller with ``prompts:execute``); ``draft: true`` for the playground, which needs
edit permission and a person (the Models service forwards the caller's identity,
design §13a); and ``inline`` content a pipeline node carries.
"""

from aws_lambda_powertools import Logger
from deps import create_service, require_permission, require_person
from handler import app, tracer

from models import CompileRequest, CompileResponse, ResolveReferenceResponse
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import UnauthorizedError, ValidationError

logger = Logger(child=True)

# Sentinels that mean "tenant was NOT explicitly provided" — the IAM strategy
# falls back to ``system`` when a service call omits ``X-Tenant-ID``, and ``""``
# is the empty/unresolved case. ``default`` is a real, addressable tenant.
_UNRESOLVED_TENANTS = {"", "system"}


def _require_tenant(ctx) -> None:
    """Reject a tenant-less service call rather than resolving the wrong tenant."""
    if not ctx.tenant_id or ctx.tenant_id in _UNRESOLVED_TENANTS:
        raise UnauthorizedError("X-Tenant-ID is required for this request")


@app.post("/prompts/<prompt_ref>/compile")
@tracer.capture_method
def compile_prompt(prompt_ref: str):
    """``prompt_ref`` is a prompt id or a slug — see ``PromptService.resolve_prompt_id``."""
    ctx = get_current_context()
    require_permission(ctx, "prompts:execute")
    _require_tenant(ctx)
    body = parse_request_body(app, CompileRequest)
    service = create_service(ctx.tenant_id)

    if body.inline is not None:
        result = service.compile_inline(body.inline.to_domain(), body.variables)
        return json_response(CompileResponse.from_domain(result))

    prompt_id = service.resolve_prompt_id(prompt_ref)
    if body.draft:
        require_person(ctx, "A draft compile")
        require_permission(ctx, "prompts:update")
        result = service.compile_draft(prompt_id, body.variables)
        return json_response(CompileResponse.from_domain(result))

    result = service.compile(
        prompt_id,
        values=body.variables,
        version=body.version,
        label=body.label,
        range_=body.range,
        requested_by=ctx.user_id,
    )
    return json_response(CompileResponse.from_domain(result))


@app.get("/prompts/<prompt_ref>/resolve")
@tracer.capture_method
def resolve_reference(prompt_ref: str):
    """The exact version a reference names, without rendering (pinning).

    A pipeline execution resolves each of its bindings once, when the first node
    needs it, and pins that version for every step, Map iteration, retry and
    collect; this is the call it makes. Query: at most one of ``version``,
    ``label``, ``range``; none means the newest version.
    """
    ctx = get_current_context()
    require_permission(ctx, "prompts:read")
    _require_tenant(ctx)
    params = app.current_event.query_string_parameters or {}
    chosen = {k: params[k] for k in ("version", "label", "range") if params.get(k)}
    if len(chosen) > 1:
        raise ValidationError("give at most one of version, label or range")
    service = create_service(ctx.tenant_id)
    prompt_id = service.resolve_prompt_id(prompt_ref)
    meta = service.get_prompt(prompt_id)
    resolved = service.resolve_version(
        meta,
        version=chosen.get("version"),
        label=chosen.get("label"),
        range_=chosen.get("range"),
    )
    version = service.get_version(prompt_id, resolved)
    return json_response(
        ResolveReferenceResponse(
            prompt_id=prompt_id,
            slug=meta.slug,
            version=resolved,
            content_digest=version.content_digest,
            resolved_against=next(iter(chosen), "latest"),
        )
    )
