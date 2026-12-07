"""Prompt catalog routes — create, list, get, update, archive, restore, duplicate.

The list filters are the v2 facet axes: modality and capability, not
provider or model type. A caller asks "what consumes video?" or "what needs tool
use?", never "what is a Bedrock prompt?" — the destination is the Models
Service's concern, and leaking it here would re-couple the catalog to providers.

"""

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.openapi.params import Query
from deps import create_service, require_permission
from handler import app, tracer

from models import (
    CreatePromptRequest,
    DuplicatePromptRequest,
    PromptResponse,
    PromptSummary,
    UpdatePromptRequest,
)
from shared_utilities import (
    get_current_context,
    json_response,
    paginated_response,
    parse_request_body,
)
from shared_utilities.exceptions import ValidationError

logger = Logger(child=True)

# The wire spells capabilities in camelCase; ``CapabilityRequirements`` fields are
# snake_case. Mapping explicitly (rather than converting) also closes the
# silent-empty-result hole: an unknown facet used to fall through ``getattr(...,
# default=False)`` and return zero prompts, which reads as "none match" rather
# than "you asked for a facet that does not exist".
_CAPABILITY_FACETS = {
    "needsRoles": "needs_roles",
    "needsToolUse": "needs_tool_use",
    "needsMultimodal": "needs_multimodal",
    "needsStreaming": "needs_streaming",
    "needsJsonOutput": "needs_json_output",
    "needsTimeBasedSegmentation": "needs_time_based_segmentation",
    "needsEntityAnchor": "needs_entity_anchor",
}


def _resolve_capability(capability: str | None) -> str | None:
    if not capability:
        return None
    try:
        return _CAPABILITY_FACETS[capability]
    except KeyError:
        supported = ", ".join(sorted(_CAPABILITY_FACETS))
        raise ValidationError(
            f"Unknown capability facet '{capability}'. Supported: {supported}",
            field="capability",
        ) from None


@app.post("/prompts")
@tracer.capture_method
def create_prompt():
    ctx = get_current_context()
    require_permission(ctx, "prompts:create")
    body = parse_request_body(app, CreatePromptRequest)
    service = create_service(ctx.tenant_id)
    meta = service.create_prompt(
        name=body.name,
        slug=body.slug,
        description=body.description,
        tags=body.tags,
        team_id=body.team_id,
        # ``exclude_none`` would drop an intentional ``null`` (a cleared
        # ``output_contract``); ``exclude_unset`` drops only what the client
        # never sent, letting the domain apply its own defaults.
        draft_content=body.draft.model_dump(exclude_unset=True) if body.draft else None,
        user_id=ctx.user_id,
    )
    return json_response(PromptResponse.from_domain(meta), status_code=201)


@app.get("/prompts")
@tracer.capture_method
def list_prompts(
    page_size: int = Query(default=20, ge=1, le=100, alias="pageSize"),
    cursor: str | None = Query(default=None),
    q: str | None = Query(default=None),
    category: str | None = Query(default=None),
    input_modality: str | None = Query(default=None, alias="inputModality"),
    output_modality: str | None = Query(default=None, alias="outputModality"),
    capability: str | None = Query(default=None),
    # ``list[str]``, not ``str``: API Gateway hands Powertools a single
    # ``queryStringParameters`` value, and its OpenAPI validator splits that
    # value on commas before binding. A ``str`` annotation therefore 422s on
    # ``?tags=a,b`` — the exact multi-tag query the catalog exists to serve —
    # instead of reaching the handler.
    tags: list[str] | None = Query(default=None),
    status: str | None = Query(default=None),
    owner: str | None = Query(default=None),
    sort: str = Query(default="updatedAt"),
):
    ctx = get_current_context()
    require_permission(ctx, "prompts:read")
    service = create_service(ctx.tenant_id)

    resolved_owner = ctx.user_id if owner == "me" else owner
    filters = {
        "q": q,
        "category": category,
        "input_modality": input_modality,
        "output_modality": output_modality,
        "capability": _resolve_capability(capability),
        "tags": [t.strip() for t in tags if t.strip()] if tags else None,
        "status": status,
        "owner": resolved_owner,
        "include_archived": status == "archived",
    }
    prompts, next_cursor = service.list_prompts(
        filters=filters, sort=sort, page_size=page_size, cursor=cursor
    )
    items = [
        PromptSummary.from_domain(p).model_dump(mode="json", by_alias=True, exclude_none=True)
        for p in prompts
    ]
    return paginated_response(
        items=items,
        next_cursor=next_cursor,
        has_more=next_cursor is not None,
        page_size=page_size,
        convert_case=False,
    )


@app.get("/prompts/<prompt_ref>")
@tracer.capture_method
def get_prompt(prompt_ref: str):
    """``prompt_ref`` is a prompt id or a slug — see ``PromptService.resolve_prompt_id``."""
    ctx = get_current_context()
    require_permission(ctx, "prompts:read")
    service = create_service(ctx.tenant_id)
    meta = service.get_prompt(service.resolve_prompt_id(prompt_ref))
    return json_response(PromptResponse.from_domain(meta))


@app.get("/prompts/<prompt_ref>/name-history")
@tracer.capture_method
def get_prompt_name_history(prompt_ref: str):
    """Every display name the prompt has had, oldest first.

    Provenance stamps snapshot the name at write time; this is how a reader
    correlates an old ``nameAtWrite`` with the prompt as it is called today.
    """
    ctx = get_current_context()
    require_permission(ctx, "prompts:read")
    service = create_service(ctx.tenant_id)
    prompt_id = service.resolve_prompt_id(prompt_ref)
    return json_response({"prompt_id": prompt_id, "revisions": service.name_history(prompt_id)})


@app.patch("/prompts/<prompt_id>")
@tracer.capture_method
def update_prompt(prompt_id: str):
    ctx = get_current_context()
    require_permission(ctx, "prompts:update")
    body = parse_request_body(app, UpdatePromptRequest)
    updates = body.model_dump(exclude_unset=True)
    service = create_service(ctx.tenant_id)
    meta = service.update_metadata(prompt_id, updates, ctx.user_id)
    return json_response(PromptResponse.from_domain(meta))


@app.delete("/prompts/<prompt_id>")
@tracer.capture_method
def archive_prompt(prompt_id: str):
    ctx = get_current_context()
    require_permission(ctx, "prompts:delete")
    service = create_service(ctx.tenant_id)
    meta = service.archive_prompt(prompt_id, ctx.user_id)
    return json_response(PromptResponse.from_domain(meta))


@app.post("/prompts/<prompt_id>/restore")
@tracer.capture_method
def restore_prompt(prompt_id: str):
    ctx = get_current_context()
    require_permission(ctx, "prompts:delete")
    service = create_service(ctx.tenant_id)
    meta = service.restore_prompt(prompt_id, ctx.user_id)
    return json_response(PromptResponse.from_domain(meta))


@app.post("/prompts/<prompt_id>/duplicate")
@tracer.capture_method
def duplicate_prompt(prompt_id: str):
    ctx = get_current_context()
    require_permission(ctx, "prompts:create")
    body = parse_request_body(app, DuplicatePromptRequest)
    service = create_service(ctx.tenant_id)
    meta = service.duplicate_prompt(prompt_id, ctx.user_id, new_name=body.name)
    return json_response(PromptResponse.from_domain(meta), status_code=201)
