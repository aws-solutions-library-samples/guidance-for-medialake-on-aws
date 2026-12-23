"""Bindings routes — validate a node's variable names, write the binding, remove it.

The pipeline-authoring half of the compile contract. A pipeline node stores
``{"prompt": {"promptId": <ref>, "range": "^2"}, "variables": {name: "{{path}}"}}``;
Pipelines create/update call this (as the ``pipelines-api`` service principal on
the saving user's behalf) and refuse a mismatched binding; the canvas calls it as
the user to build the variables form from the returned declaration.

When the body names the pipeline and node, the ``BINDING#`` row is written here,
synchronously, so archive and label delete can read it without the
Pipelines service. ``/bindings/remove`` is called when a pipeline delete is
accepted.
"""

from aws_lambda_powertools import Logger
from deps import create_service, require_permission, require_person
from handler import app, tracer

from models import (
    BindingResponse,
    BindingValidationResponse,
    RemoveBindingsRequest,
    ValidateBindingsRequest,
)
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import ValidationError

logger = Logger(child=True)


@app.post("/prompts/<prompt_ref>/bindings/validate")
@tracer.capture_method
def validate_bindings(prompt_ref: str):
    ctx = get_current_context()
    require_permission(ctx, "prompts:read")
    body = parse_request_body(app, ValidateBindingsRequest)
    if body.binding is not None:
        # A binding write is a pipeline save, which a person made.
        require_person(ctx, "Writing a prompt binding")
    service = create_service(ctx.tenant_id)
    binding = body.binding.model_dump() if body.binding else None
    if binding is not None and not binding.get("prompt_ref"):
        binding["prompt_ref"] = prompt_ref
    result = service.validate_bindings(
        service.resolve_prompt_id(prompt_ref),
        variable_names=body.variable_names,
        version=body.version,
        label=body.label,
        range_=body.range,
        binding=binding,
        model=body.model.model_dump(exclude_none=True) if body.model else None,
    )
    return json_response(BindingValidationResponse.from_domain(result))


@app.get("/prompts/<prompt_ref>/bindings")
@tracer.capture_method
def list_bindings(prompt_ref: str):
    ctx = get_current_context()
    require_permission(ctx, "prompts:read")
    service = create_service(ctx.tenant_id)
    bindings = service.list_bindings(service.resolve_prompt_id(prompt_ref))
    items = [
        BindingResponse.model_validate(b, from_attributes=True).model_dump(
            mode="json", by_alias=True, exclude_none=True
        )
        for b in bindings
    ]
    return json_response({"items": items}, convert_case=False)


@app.post("/prompts/<prompt_ref>/bindings/remove")
@tracer.capture_method
def remove_bindings(prompt_ref: str):
    ctx = get_current_context()
    require_permission(ctx, "prompts:read")
    body = parse_request_body(app, RemoveBindingsRequest)
    service = create_service(ctx.tenant_id)
    removed = service.remove_pipeline_bindings(
        service.resolve_prompt_id(prompt_ref), body.pipeline_id
    )
    return json_response({"removed": removed})


@app.get("/prompts/followers")
@tracer.capture_method
def followers():
    """Everything that follows a model alias: the prompts whose latest version
    recommends it and the pipeline bindings whose node runs on it. The Models service
    calls this when an alias is re-pointed, to fit-check each follower against the new
    routes. Query: ``alias`` (required)."""
    ctx = get_current_context()
    require_permission(ctx, "prompts:read")
    params = app.current_event.query_string_parameters or {}
    alias = str(params.get("alias") or "").strip()
    if not alias:
        raise ValidationError("alias is required")
    service = create_service(ctx.tenant_id)
    prompts, bindings = service.followers_of_alias(alias)
    return json_response(
        {
            "alias": alias,
            "prompts": [
                {
                    "promptId": m.prompt_id,
                    "slug": m.slug,
                    "name": m.name,
                    "version": m.latest_version,
                    "owner": m.owner,
                }
                for m in prompts
            ],
            "bindings": [
                BindingResponse.model_validate(b, from_attributes=True).model_dump(
                    by_alias=True, exclude_none=True
                )
                for b in bindings
            ],
        }
    )
