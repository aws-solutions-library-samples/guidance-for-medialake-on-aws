"""Version routes — list, get, publish preview, publish."""

from aws_lambda_powertools import Logger
from deps import (
    create_service,
    is_person,
    is_templates_destination,
    require_permission,
)
from handler import app, tracer

from models import PublishPreviewResponse, PublishVersionRequest, VersionResponse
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


@app.post("/prompts/<prompt_id>/versions/preview")
@tracer.capture_method
def preview_publish(prompt_id: str):
    """The computed bump, the plain-language signature diff and the bindings a major
    would leave behind."""
    ctx = get_current_context()
    require_permission(ctx, "prompts:publish")
    service = create_service(ctx.tenant_id)
    return json_response(PublishPreviewResponse.model_validate(service.preview_publish(prompt_id)))


@app.get("/prompts/<prompt_ref>/versions/<version>")
@tracer.capture_method
def get_version(prompt_ref: str, version: str):
    ctx = get_current_context()
    require_permission(ctx, "prompts:read")
    service = create_service(ctx.tenant_id)
    resolved = service.get_version(service.resolve_prompt_id(prompt_ref), version)
    return json_response(VersionResponse.from_domain(resolved))


@app.post("/prompts/<prompt_id>/versions")
@tracer.capture_method
def publish_version(prompt_id: str):
    """Publish the draft. ``bump`` may raise the computed bump (a smaller one is 422);
    ``version`` is accepted only from the Templates destination; a service
    principal without a person may not publish a major."""
    ctx = get_current_context()
    require_permission(ctx, "prompts:publish")
    body = parse_request_body(app, PublishVersionRequest)
    service = create_service(ctx.tenant_id)
    version = service.publish_version(
        prompt_id,
        ctx.user_id,
        release_notes=body.release_notes,
        bump=body.bump,
        move_labels=body.move_labels,
        version=body.version,
        source_template_version=body.source_template_version,
        from_templates_destination=is_templates_destination(ctx),
        is_person=is_person(ctx),
    )
    return json_response(VersionResponse.from_domain(version), status_code=201)
