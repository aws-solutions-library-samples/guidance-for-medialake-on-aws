"""Core version reads.

``GET /entities/{id}/versions``
    The entity's core snapshots, newest first
    (``contracts/entity-activity/core-versions.schema.json``).

``GET /entities/{id}/versions/diff?from={n}&to={n}``
    Field differences between two snapshots
    (``contracts/entity-activity/core-version-diff.schema.json``).

Core versions never include metadata; namespace versions keep their own routes.
Both are reads under ``entities:read``: a snapshot is the entity's own core state,
which the detail read already shows.
"""

from __future__ import annotations

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from domain.core_versions import diff_core_versions, version_summary
from handler import app, tracer
from infra.repositories import EntityRepository

from shared_utilities import get_current_context, json_response

_repository = EntityRepository()

_DEFAULT_PAGE_SIZE = 50
_MAX_PAGE_SIZE = 100


def _int_param(params: dict, name: str) -> int:
    raw = params.get(name)
    try:
        value = int(str(raw))
    except (TypeError, ValueError) as exc:
        raise BadRequestError(f"'{name}' must be a positive integer version") from exc
    if value < 1:
        raise BadRequestError(f"'{name}' must be a positive integer version")
    return value


@app.get("/entities/<entity_id>/versions")
@tracer.capture_method
def list_core_versions(entity_id: str):
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    core = _repository.get(ctx.tenant_id, entity_id, with_metadata=False)
    if core is None:
        raise NotFoundError(f"Entity '{entity_id}' not found")
    try:
        page_size = max(1, min(int(params.get("pageSize", _DEFAULT_PAGE_SIZE)), _MAX_PAGE_SIZE))
    except (TypeError, ValueError):
        page_size = _DEFAULT_PAGE_SIZE
    snapshots, next_cursor = _repository.list_core_versions(
        ctx.tenant_id, entity_id, limit=page_size, cursor=params.get("cursor")
    )
    return json_response(
        {
            "entityId": entity_id,
            "currentVersion": int(core.get("core_version") or 1),
            "items": [version_summary(s) for s in snapshots],
            "nextCursor": next_cursor,
        }
    )


@app.get("/entities/<entity_id>/versions/diff")
@tracer.capture_method
def diff_core_versions_route(entity_id: str):
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    from_version = _int_param(params, "from")
    to_version = _int_param(params, "to")
    before = _repository.get_core_version(ctx.tenant_id, entity_id, from_version)
    after = _repository.get_core_version(ctx.tenant_id, entity_id, to_version)
    if before is None or after is None:
        missing = from_version if before is None else to_version
        raise NotFoundError(f"Core version {missing} not found on entity '{entity_id}'")
    return json_response(diff_core_versions(entity_id, before, after))
