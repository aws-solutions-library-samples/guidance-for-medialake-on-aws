"""Bindings route — validate a consumer's slot names against a prompt, before it runs.

The workflow-authoring half of the compile contract. A pipeline node stores
``{"prompt": {"promptId": <ref>, "alias": ...}, "slots": {name: "{{path}}"}}``,
and until this route existed nothing checked that map against the prompt's
declared slots: a renamed slot on either side degraded to an empty render at
execution. Pipelines create/update call this (as the ``pipelines-api`` service
principal, ``prompts:read``) and refuse a mismatched binding; the canvas calls it
as the user to build the slot form from the returned declaration.

Names only — the values are ``{{path}}`` expressions the node resolves at
execution and cannot be typed here. No render, no gates.

"""

from aws_lambda_powertools import Logger
from deps import create_service, require_permission
from handler import app, tracer

from models import BindingValidationResponse, ValidateBindingsRequest
from shared_utilities import get_current_context, json_response, parse_request_body

logger = Logger(child=True)


@app.post("/prompts/<prompt_ref>/bindings/validate")
@tracer.capture_method
def validate_bindings(prompt_ref: str):
    """``prompt_ref`` is a prompt id or a slug — see ``PromptService.resolve_prompt_id``."""
    ctx = get_current_context()
    require_permission(ctx, "prompts:read")
    body = parse_request_body(app, ValidateBindingsRequest)
    service = create_service(ctx.tenant_id)
    result = service.validate_bindings(
        service.resolve_prompt_id(prompt_ref),
        alias=body.alias,
        version=body.version,
        slot_names=body.slot_names,
    )
    return json_response(BindingValidationResponse.from_domain(result))
