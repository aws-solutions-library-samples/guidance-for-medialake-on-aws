"""Per-user, per-Space preferences: one free-form JSON item per key.

``/me/spaces/{spaceId}/prefs`` lists a Space's items by key prefix (paginated);
``/me/spaces/{spaceId}/prefs/{key}`` reads, writes and deletes one.

Self-scoped like every ``/me`` route: the tenant and user come from the authorizer
context, never from the request, so a caller reaches only their own items in their own
tenant. The Space id in the path only picks a sort-key range inside that partition.

Item values are the caller's own data: they are returned exactly as written, with no
snake_case to camelCase conversion of their keys.
"""

import os
from urllib.parse import unquote

from aws_lambda_powertools.event_handler.openapi.params import Query
from aws_lambda_powertools.metrics import MetricUnit
from handler import app, tracer
from repository import MeRepository

from models import (
    PutSpacePreferenceRequest,
    check_space_id,
    check_space_pref_key,
    check_space_pref_prefix,
)
from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    no_content_response,
    paginated_response,
    parse_request_body,
)
from shared_utilities.exceptions import ValidationError
from shared_utilities.request_context import require_tenant_id

_repository = MeRepository(os.environ.get("ME_TABLE_NAME", ""))


def _checked(check, value: str, field: str) -> str:
    try:
        return check(value)
    except ValueError as exc:
        raise ValidationError(str(exc), field=field) from None


def _from_path(check, raw: str, field: str) -> str:
    """A path segment, percent-decoded once, then checked.

    The browser sends ``encodeURIComponent(key)``, so ``tabs:<sessionId>`` arrives as
    ``tabs%3A<sessionId>``: API Gateway's ``path`` keeps the escapes and Powertools
    hands the matched segment over as is (dev5: 400 "Invalid preference key"). Decoding
    exactly once means ``%23`` or ``%2F`` becomes ``#`` or ``/`` and the check refuses
    it, and a doubly encoded ``%253A`` stays ``%3A`` and is refused too.
    """
    return _checked(check, unquote(raw), field)


@app.get("/me/spaces/<space_id>/prefs")
@tracer.capture_method
def list_space_preferences(
    space_id: str,
    prefix: str = Query(default="", description="Key prefix"),
    page_size: int = Query(default=50, ge=1, le=100, alias="pageSize"),
    cursor: str | None = Query(default=None, description="Pagination cursor"),
):
    """The caller's items in one Space whose key starts with ``prefix``."""
    ctx = get_current_context()
    from handler import metrics

    metrics.add_metric(name="ListSpacePreferences", unit=MetricUnit.Count, value=1)
    items, next_cursor = _repository.list_space_preferences(
        require_tenant_id(ctx),
        ctx.user_id,
        _from_path(check_space_id, space_id, "spaceId"),
        prefix=_checked(check_space_pref_prefix, prefix, "prefix"),
        limit=page_size,
        cursor=cursor,
    )
    return paginated_response(
        items=items,
        next_cursor=next_cursor,
        has_more=next_cursor is not None,
        page_size=page_size,
        convert_case=False,
    )


@app.get("/me/spaces/<space_id>/prefs/<key>")
@tracer.capture_method
def get_space_preference(space_id: str, key: str):
    """One item, or 404."""
    ctx = get_current_context()
    from handler import metrics

    metrics.add_metric(name="GetSpacePreference", unit=MetricUnit.Count, value=1)
    item = _repository.get_space_preference(
        require_tenant_id(ctx),
        ctx.user_id,
        _from_path(check_space_id, space_id, "spaceId"),
        _from_path(check_space_pref_key, key, "key"),
    )
    if item is None:
        return error_response(404, "NOT_FOUND", "That preference does not exist.")
    return json_response(item, convert_case=False)


@app.put("/me/spaces/<space_id>/prefs/<key>")
@tracer.capture_method
def put_space_preference(space_id: str, key: str):
    """Create or replace one item. Body: ``{"value": <any JSON>}``."""
    ctx = get_current_context()
    from handler import metrics

    metrics.add_metric(name="PutSpacePreference", unit=MetricUnit.Count, value=1)
    space_id = _from_path(check_space_id, space_id, "spaceId")
    key = _from_path(check_space_pref_key, key, "key")
    try:
        request = parse_request_body(app, PutSpacePreferenceRequest)
    except RecursionError:
        # A body nested deeper than the JSON parser's stack. shortcut: guarded here only; the
        # shared ``parse_request_body`` and the sibling /me routes still let it escape.
        raise ValidationError("The request body is nested too deeply", field="value") from None
    item = _repository.put_space_preference(
        require_tenant_id(ctx), ctx.user_id, space_id, key, request.value
    )
    return json_response(item, convert_case=False)


@app.delete("/me/spaces/<space_id>/prefs/<key>")
@tracer.capture_method
def delete_space_preference(space_id: str, key: str):
    """Delete one item, or 404."""
    ctx = get_current_context()
    from handler import metrics

    metrics.add_metric(name="DeleteSpacePreference", unit=MetricUnit.Count, value=1)
    deleted = _repository.delete_space_preference(
        require_tenant_id(ctx),
        ctx.user_id,
        _from_path(check_space_id, space_id, "spaceId"),
        _from_path(check_space_pref_key, key, "key"),
    )
    if not deleted:
        return error_response(404, "NOT_FOUND", "That preference does not exist.")
    return no_content_response()
