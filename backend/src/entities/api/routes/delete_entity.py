"""Entity soft-delete routes.

* ``DELETE /entities/<entity_id>`` deletes one entity.
* ``POST /entities/bulk/delete`` deletes up to 100 entities.

Both routes use :func:`_delete_one`: a tenant-keyed move to Trash whose
``EntityDeleted`` and ``EntityTrashed`` events are committed with the change (the
Activity relay publishes them), then best-effort key-art release. Bulk execution is
deliberately serial because the repository and art adapters share boto clients that are
not safe to use concurrently.
"""

import time
from dataclasses import dataclass
from typing import Literal

from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.activity import ActivityContext
from domain.events import EntityDeleted, EntityTrashed
from domain.write_errors import EntityWriteError
from handler import app, count_size_refusal, logger, tracer
from infra.art_merge import release_key_art
from infra.repositories import EntityRepository
from pydantic import Field, field_validator
from routes._provenance import activity_context

from shared_utilities import (
    get_current_context,
    json_response,
    no_content_response,
    parse_request_body,
)
from shared_utilities.models import BaseRequest

_repository = EntityRepository()

#: Most ids one bulk request may name. The client resubmits only the bounded
#: ``notAttempted`` remainder when serial execution exhausts the start budget.
MAX_BULK_DELETE = 100

#: Wall-clock budget for STARTING serial deletes in one request, leaving time inside
#: API Gateway's integration timeout to return the ordered, resubmittable remainder.
_BULK_TIME_BUDGET_SECONDS = 20.0

#: Longest accepted entity id; real ids are far shorter. Bounds validation work and
#: what a rejected request can echo.
_MAX_ENTITY_ID_LENGTH = 128

CODE_NOT_FOUND = "NOT_FOUND"
CODE_NOT_ATTEMPTED = "NOT_ATTEMPTED"
CODE_INTERNAL = "INTERNAL_ERROR"

Result = Literal["deleted", "notFound", "rejected", "notAttempted"]


@dataclass(frozen=True)
class _Outcome:
    entity_id: str
    result: Result
    code: str | None = None
    message: str | None = None

    def as_result(self) -> dict:
        result: dict = {"entityId": self.entity_id, "result": self.result}
        if self.code is not None:
            result["code"] = self.code
        if self.message is not None:
            result["message"] = self.message
        return result


def _delete_one(tenant_id: str, write_ctx: ActivityContext, entity_id: str) -> _Outcome:
    """Move one entity to Trash and clean up its art best-effort.

    ``EntityDeleted`` is committed with the change and published by the Activity
    relay, so a delete can no longer succeed without its event. Deleting an entity
    already in Trash succeeds without writing anything.
    """
    deleted = _repository.soft_delete(
        tenant_id,
        entity_id,
        ctx=write_ctx,
        # EntityDeleted removes the projections; EntityTrashed is the audit record,
        # named like EntityRestored and EntityPurged.
        event_for=lambda after: [
            EntityDeleted(
                entity_id=entity_id,
                tenant_id=tenant_id,
                performed_by=write_ctx.actor_id,
            ),
            EntityTrashed(
                entity_id=entity_id,
                tenant_id=tenant_id,
                performed_by=write_ctx.actor_id,
                purge_at=str((after or {}).get("purge_at") or ""),
            ),
        ],
    )
    if deleted is None:
        return _Outcome(
            entity_id,
            "notFound",
            code=CODE_NOT_FOUND,
            message="entity not found",
        )

    # The tombstone is authoritative. Art cleanup must not prevent projection consumers
    # from learning about it, so failures are logged and left for later reclamation.
    try:
        release_key_art(tenant_id=tenant_id, entity_id=entity_id)
    except Exception:  # noqa: BLE001 — cleanup is best-effort after the durable delete
        logger.exception("entity delete: key-art release failed", extra={"entity_id": entity_id})
    return _Outcome(entity_id, "deleted")


class BulkDeleteEntitiesRequest(BaseRequest):
    """Body of ``POST /entities/bulk/delete``."""

    entity_ids: list[str] = Field(min_length=1, max_length=MAX_BULK_DELETE)

    @field_validator("entity_ids")
    @classmethod
    def _ids_are_bounded_and_unique(cls, value: list[str]) -> list[str]:
        cleaned = [entity_id.strip() for entity_id in value]
        if any(not entity_id or len(entity_id) > _MAX_ENTITY_ID_LENGTH for entity_id in cleaned):
            raise ValueError(
                "entityIds entries must be non-empty and at most "
                f"{_MAX_ENTITY_ID_LENGTH} characters"
            )
        return list(dict.fromkeys(cleaned))


@app.post("/entities/bulk/delete")
@tracer.capture_method
def bulk_delete_entities():
    """Soft-delete entities serially and return outcomes in first-seen order.

    Once the 20-second start budget is exhausted, remaining ids are untouched and
    reported as ``notAttempted`` for bounded client resubmission.
    """
    ctx = get_current_context()
    body = parse_request_body(app, BulkDeleteEntitiesRequest)
    deadline = time.monotonic() + _BULK_TIME_BUDGET_SECONDS
    outcomes: list[_Outcome] = []
    stamp = activity_context(ctx).stamp

    for entity_id in body.entity_ids:
        if time.monotonic() >= deadline:
            outcomes.append(
                _Outcome(
                    entity_id,
                    "notAttempted",
                    code=CODE_NOT_ATTEMPTED,
                    message="time budget exhausted before this entity was attempted; resubmit it",
                )
            )
            continue
        try:
            # Each entity is its own operation, with its own Activity row.
            outcomes.append(_delete_one(ctx.tenant_id, ActivityContext(stamp=stamp), entity_id))
        except EntityWriteError as exc:
            count_size_refusal(exc)
            outcomes.append(_Outcome(entity_id, "rejected", code=exc.code, message=exc.message))
        except Exception:  # noqa: BLE001 — one infrastructure failure must not stop the batch
            logger.exception("bulk delete: entity failed", extra={"entity_id": entity_id})
            outcomes.append(
                _Outcome(
                    entity_id,
                    "rejected",
                    code=CODE_INTERNAL,
                    message="internal error",
                )
            )

    deleted = sum(1 for outcome in outcomes if outcome.result == "deleted")
    not_attempted = sum(1 for outcome in outcomes if outcome.result == "notAttempted")
    return json_response(
        data={
            "deleted": deleted,
            "failed": len(outcomes) - deleted - not_attempted,
            "notAttempted": not_attempted,
            "results": [outcome.as_result() for outcome in outcomes],
        }
    )


@app.delete("/entities/<entity_id>")
@tracer.capture_method
def delete_entity(entity_id: str):
    """Move one entity to Trash (its ``EntityDeleted`` is relayed). Returns 204."""
    ctx = get_current_context()
    outcome = _delete_one(ctx.tenant_id, activity_context(ctx), entity_id)
    if outcome.result == "notFound":
        raise NotFoundError(f"Entity '{entity_id}' not found")
    return no_content_response()
