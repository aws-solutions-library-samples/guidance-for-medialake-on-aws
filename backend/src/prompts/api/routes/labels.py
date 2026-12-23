"""Label routes — list, set (create or move), delete.

``latest`` is maintained by publish and read-only here (PROMPTS-034). Moving a
label that pipeline bindings use is a rollback and is allowed after ``confirm``;
deleting one that bindings use is refused (PROMPTS-036).
"""

from aws_lambda_powertools import Logger
from deps import create_service, require_permission
from handler import app, tracer

from models import LabelsResponse, PromptResponse, SetLabelRequest
from shared_utilities import get_current_context, json_response, parse_request_body

logger = Logger(child=True)


@app.get("/prompts/<prompt_ref>/labels")
@tracer.capture_method
def list_labels(prompt_ref: str):
    ctx = get_current_context()
    require_permission(ctx, "prompts:read")
    service = create_service(ctx.tenant_id)
    prompt_id = service.resolve_prompt_id(prompt_ref)
    return json_response(LabelsResponse(prompt_id=prompt_id, labels=service.list_labels(prompt_id)))


@app.put("/prompts/<prompt_id>/labels/<label>")
@tracer.capture_method
def set_label(prompt_id: str, label: str):
    ctx = get_current_context()
    require_permission(ctx, "prompts:publish")
    body = parse_request_body(app, SetLabelRequest)
    service = create_service(ctx.tenant_id)
    meta = service.set_label(prompt_id, label, body.version, ctx.user_id, confirm=body.confirm)
    return json_response(PromptResponse.from_domain(meta))


@app.delete("/prompts/<prompt_id>/labels/<label>")
@tracer.capture_method
def delete_label(prompt_id: str, label: str):
    ctx = get_current_context()
    require_permission(ctx, "prompts:publish")
    service = create_service(ctx.tenant_id)
    meta = service.delete_label(prompt_id, label, ctx.user_id)
    return json_response(PromptResponse.from_domain(meta))
