"""Export and import — the whole prompt as YAML in the template ``body.yaml`` shape.

``GET /prompts/{ref}/export?version=`` writes ``{slug, description, tags, promptType,
draft: <content>}`` — the exact shape ``extensions/templates/resources/prompts/*/body.yaml``
carries, so an exported prompt can be dropped into a template, and a template body
can be imported here. ``POST /prompts/import`` creates a prompt from that YAML,
validating the content as a draft (shape errors are 422s).
"""

from typing import Any

import yaml
from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler import Response
from aws_lambda_powertools.event_handler.openapi.params import Query
from deps import create_service, require_permission
from handler import app, tracer

from models import ContentRequest, CreatePromptRequest, PromptResponse, _ContentResponse
from shared_utilities import get_current_context, json_response
from shared_utilities.exceptions import ValidationError

logger = Logger(child=True)


def export_document(meta: Any, content: Any) -> dict[str, Any]:
    """The ``body.yaml`` document for ``content`` (camelCase keys, as templates use)."""
    draft = _ContentResponse(**_ContentResponse._content_fields(content)).model_dump(
        mode="json", by_alias=True, exclude_none=True
    )
    return {
        "slug": meta.slug,
        "name": meta.name,
        "description": meta.description,
        "tags": list(meta.tags),
        "promptType": meta.prompt_type.value,
        "draft": draft,
    }


@app.get("/prompts/<prompt_ref>/export")
@tracer.capture_method
def export_prompt(prompt_ref: str, version: str | None = Query(default=None)):
    ctx = get_current_context()
    require_permission(ctx, "prompts:read")
    service = create_service(ctx.tenant_id)
    prompt_id = service.resolve_prompt_id(prompt_ref)
    meta = service.get_prompt(prompt_id)
    content = service.get_version(prompt_id, version) if version else service.get_draft(prompt_id)
    document = export_document(meta, content)
    body = yaml.safe_dump(document, sort_keys=False, allow_unicode=True)
    return Response(status_code=200, content_type="application/yaml", body=body)


@app.post("/prompts/import")
@tracer.capture_method
def import_prompt():
    ctx = get_current_context()
    require_permission(ctx, "prompts:create")
    raw = app.current_event.body or ""
    try:
        document = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise ValidationError(f"Invalid YAML: {exc}") from exc
    if not isinstance(document, dict):
        raise ValidationError("The import document must be a mapping")
    draft = document.get("draft")
    if not isinstance(draft, dict):
        raise ValidationError("The import document needs a 'draft' mapping", field="draft")
    name = document.get("name") or str(document.get("slug") or "").replace("-", " ").title()
    if not name:
        raise ValidationError("The import document needs a name or slug", field="name")

    content = ContentRequest.model_validate(draft)
    request = CreatePromptRequest.model_validate(
        {
            "name": name,
            "slug": document.get("slug"),
            "description": document.get("description") or "",
            "tags": document.get("tags") or [],
            "promptType": document.get("promptType") or content.prompt_type,
        }
    )
    service = create_service(ctx.tenant_id)
    meta = service.create_prompt(
        name=request.name,
        slug=request.slug,
        description=request.description,
        tags=request.tags,
        team_id=None,
        prompt_type=request.prompt_type,
        draft_content=content.to_domain(),
        user_id=ctx.user_id,
    )
    return json_response(PromptResponse.from_domain(meta), status_code=201)
