"""``POST /entities/batch-get`` — read up to 100 entities by id, with the caller's access applied.

The read side of ``POST /entities/batch`` (which only writes). A surface that holds entity
references, such as a collection, sends the ids it holds and gets one summary per id, in
request order, each with a typed ``result``:

- ``found``: the entity is readable by the caller. The summary carries id, type, name,
  status and the resolved art (``thumbnail``, ``thumbnailAssetType``).
- ``not_found``: no such entity in the caller's tenant, or one being purged.
- ``no_access``: the caller lacks ``entities:read``, or the entity is in the trash and the
  caller lacks ``entities:restore``. Nothing about the entity is returned.

These are the same visibility rules the entity activity feed applies to the entities it
names. Duplicate ids are answered once; the answer is always 200 for an accepted body.
"""

from __future__ import annotations

from typing import Any

from handler import app, tracer
from infra.repositories import EntityRepository
from pydantic import Field
from routes.thumbnail_resolution import resolve_entity_art

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.models import BaseRequest, BaseResponse

_repository = EntityRepository()

#: Ids per request: the repository's ``batch_get`` chunk and the batch write limit.
MAX_READ_IDS = 100


class ReadEntitiesRequest(BaseRequest):
    entity_ids: list[str] = Field(min_length=1, max_length=MAX_READ_IDS)


class EntitySummary(BaseResponse):
    entity_id: str
    result: str
    entity_type_id: str | None = None
    name: str | None = None
    status: str | None = None
    lifecycle_state: str | None = None
    merged_into: str | None = None
    trashed: bool | None = None
    thumbnail: str | None = None
    thumbnail_asset_type: str | None = None


def _classify(core: dict[str, Any] | None, *, can_read: bool, can_see_trash: bool) -> str:
    if not can_read:
        return "no_access"
    if core is None or core.get("status") == "purging":
        return "not_found"
    if core.get("status") == "deleted" and not can_see_trash:
        return "no_access"
    return "found"


@app.post("/entities/batch-get")
@tracer.capture_method
def read_entities_by_ids():
    """Return one summary per requested entity id, in request order."""
    ctx = get_current_context()
    body = parse_request_body(app, ReadEntitiesRequest)
    ids = list(dict.fromkeys(body.entity_ids))

    can_read = bool(ctx.has_permission("entities:read"))
    can_see_trash = bool(ctx.has_permission("entities:restore"))
    # A caller who may not read entities learns nothing, not even which ids exist.
    cores = _repository.batch_get(ctx.tenant_id, ids) if can_read else {}

    results = {
        entity_id: _classify(cores.get(entity_id), can_read=can_read, can_see_trash=can_see_trash)
        for entity_id in ids
    }
    readable = [cores[i] for i, result in results.items() if result == "found"]
    art = resolve_entity_art(_repository, ctx.tenant_id, readable)

    items: list[EntitySummary] = []
    for entity_id in ids:
        result = results[entity_id]
        if result != "found":
            items.append(EntitySummary(entity_id=entity_id, result=result))
            continue
        core = cores[entity_id]
        entity_art = art.get(entity_id)
        items.append(
            EntitySummary(
                entity_id=entity_id,
                result=result,
                entity_type_id=core.get("entity_type_id"),
                name=core.get("name"),
                status=core.get("status"),
                lifecycle_state=core.get("lifecycle_state"),
                merged_into=core.get("merged_into"),
                trashed=core.get("status") == "deleted",
                thumbnail=entity_art.thumbnail if entity_art else None,
                thumbnail_asset_type=entity_art.asset_type if entity_art else None,
            )
        )
    return json_response({"results": [item.model_dump(by_alias=True) for item in items]})
