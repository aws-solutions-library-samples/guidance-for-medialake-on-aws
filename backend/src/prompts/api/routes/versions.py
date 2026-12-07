"""Version routes — list, get, publish, deprecate."""

from aws_lambda_powertools import Logger
from deps import create_service, require_permission
from handler import app, tracer

from models import DeprecateVersionRequest, PublishVersionRequest, VersionResponse
from shared_utilities import get_current_context, json_response, parse_request_body

logger = Logger(child=True)


@app.get("/prompts/<prompt_ref>/versions")
@tracer.capture_method
def list_versions(prompt_ref: str):
    """``prompt_ref`` is a prompt id or a slug — reads accept either (writes stay id-addressed)."""
    ctx = get_current_context()
    require_permission(ctx, "prompts:read")
    service = create_service(ctx.tenant_id)
    versions = service.list_versions(service.resolve_prompt_id(prompt_ref))
    items = [
        VersionResponse.from_domain(v).model_dump(mode="json", by_alias=True, exclude_none=True)
        for v in versions
    ]
    return json_response({"items": items}, convert_case=False)


@app.get("/prompts/<prompt_ref>/versions/<version>")
@tracer.capture_method
def get_version(prompt_ref: str, version: str):
    """``prompt_ref`` is a prompt id or a slug — reads accept either (writes stay id-addressed)."""
    ctx = get_current_context()
    require_permission(ctx, "prompts:read")
    service = create_service(ctx.tenant_id)
    resolved = service.get_version(service.resolve_prompt_id(prompt_ref), int(version))
    return json_response(VersionResponse.from_domain(resolved))


@app.post("/prompts/<prompt_id>/versions")
@tracer.capture_method
def publish_version(prompt_id: str):
    ctx = get_current_context()
    require_permission(ctx, "prompts:publish")
    body = parse_request_body(app, PublishVersionRequest)
    service = create_service(ctx.tenant_id)
    version = service.publish_version(prompt_id, body.release_notes, ctx.user_id)
    return json_response(VersionResponse.from_domain(version), status_code=201)


@app.post("/prompts/<prompt_id>/versions/<version>/deprecate")
@tracer.capture_method
def deprecate_version(prompt_id: str, version: str):
    ctx = get_current_context()
    require_permission(ctx, "prompts:publish")
    body = parse_request_body(app, DeprecateVersionRequest)
    service = create_service(ctx.tenant_id)
    deprecated = service.deprecate_version(prompt_id, int(version), body.message, ctx.user_id)
    return json_response(VersionResponse.from_domain(deprecated))
