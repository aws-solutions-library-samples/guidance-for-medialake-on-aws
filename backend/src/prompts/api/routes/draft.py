"""Draft routes — get, replace (optimistic-locked), validate, preview-compile.

``/draft/compile`` is the editor's live preview: it renders the *unpublished*
draft into IR without running the publish gates, so an author can see the output
that explains why a gate would fire rather than being blocked from seeing it.

"""

from aws_lambda_powertools import Logger
from deps import create_service, require_permission
from handler import app, tracer

from models import (
    CompileResponse,
    DraftCompileRequest,
    DraftContentRequest,
    DraftResponse,
    DraftSaveResponse,
    DraftValidationResponse,
)
from shared_utilities import get_current_context, get_header, json_response, parse_request_body

logger = Logger(child=True)

# Clients echo the draft's last-seen ``updatedAt`` here for the optimistic lock.
_LOCK_HEADER = "If-Unmodified-Since-Version"


@app.get("/prompts/<prompt_ref>/draft")
@tracer.capture_method
def get_draft(prompt_ref: str):
    """``prompt_ref`` is a prompt id or a slug — reads accept either (writes stay id-addressed)."""
    ctx = get_current_context()
    require_permission(ctx, "prompts:read")
    service = create_service(ctx.tenant_id)
    draft = service.get_draft(service.resolve_prompt_id(prompt_ref))
    return json_response(DraftResponse.from_domain(draft))


@app.put("/prompts/<prompt_id>/draft")
@tracer.capture_method
def put_draft(prompt_id: str):
    ctx = get_current_context()
    require_permission(ctx, "prompts:update")
    body = parse_request_body(app, DraftContentRequest)
    expected_updated_at = get_header(app, _LOCK_HEADER)
    service = create_service(ctx.tenant_id)
    saved, validation = service.update_draft(
        prompt_id,
        # ``exclude_unset`` (not ``exclude_none``) so an explicit ``null`` — an
        # author clearing the output contract — is honoured rather than dropped.
        body.model_dump(exclude_unset=True),
        ctx.user_id,
        expected_updated_at=expected_updated_at,
    )
    return json_response(
        DraftSaveResponse(
            draft=DraftResponse.from_domain(saved),
            validation=DraftValidationResponse.from_domain(validation),
        )
    )


@app.post("/prompts/<prompt_id>/draft/validate")
@tracer.capture_method
def validate_draft(prompt_id: str):
    ctx = get_current_context()
    require_permission(ctx, "prompts:update")
    service = create_service(ctx.tenant_id)
    validation = service.validate_draft(prompt_id)
    return json_response(DraftValidationResponse.from_domain(validation))


@app.post("/prompts/<prompt_id>/draft/compile")
@tracer.capture_method
def compile_draft(prompt_id: str):
    ctx = get_current_context()
    require_permission(ctx, "prompts:update")
    body = parse_request_body(app, DraftCompileRequest)
    service = create_service(ctx.tenant_id)
    result = service.compile_draft(
        prompt_id,
        body.slots,
        history=[turn.model_dump() for turn in body.history],
    )
    return json_response(CompileResponse.from_domain(result))
