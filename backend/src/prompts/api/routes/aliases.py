"""Alias routes — list, set, delete."""

from aws_lambda_powertools import Logger
from deps import create_service, require_permission
from handler import app, tracer

from models import AliasResponse, SetAliasRequest
from shared_utilities import get_current_context, json_response, parse_request_body

logger = Logger(child=True)


@app.get("/prompts/<prompt_ref>/aliases")
@tracer.capture_method
def list_aliases(prompt_ref: str):
    """``prompt_ref`` is a prompt id or a slug — reads accept either (writes stay id-addressed)."""
    ctx = get_current_context()
    require_permission(ctx, "prompts:read")
    service = create_service(ctx.tenant_id)
    aliases = service.list_aliases(service.resolve_prompt_id(prompt_ref))
    # Alias names are author-chosen keys, not field names: ``prod_eu`` must come
    # back as ``prod_eu``, or the caller cannot resolve the alias it just set.
    return json_response({"aliases": aliases}, preserve_keys={"aliases"})


@app.put("/prompts/<prompt_id>/aliases/<alias>")
@tracer.capture_method
def set_alias(prompt_id: str, alias: str):
    ctx = get_current_context()
    require_permission(ctx, "prompts:publish")
    body = parse_request_body(app, SetAliasRequest)
    service = create_service(ctx.tenant_id)
    previous = service.get_prompt(prompt_id).aliases.get(alias)
    service.set_alias(prompt_id, alias, body.version, ctx.user_id)
    return json_response(
        AliasResponse(
            prompt_id=prompt_id,
            alias=alias,
            version=body.version,
            previous_version=previous,
        )
    )


@app.delete("/prompts/<prompt_id>/aliases/<alias>")
@tracer.capture_method
def delete_alias(prompt_id: str, alias: str):
    ctx = get_current_context()
    require_permission(ctx, "prompts:publish")
    service = create_service(ctx.tenant_id)
    service.delete_alias(prompt_id, alias, ctx.user_id)
    return json_response(AliasResponse(prompt_id=prompt_id, alias=alias, version=None))
