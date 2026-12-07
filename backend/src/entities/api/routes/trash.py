"""Trash: list, restore, permanent delete and Empty trash.

- ``GET  /entities/trash``                    — Trash, soonest purge first; ``?q=`` searches
  names (``entities:restore``)
- ``POST /entities/{id}/restore``             — bring one back (``entities:restore``)
- ``POST /entities/{id}/purge``               — permanent delete of a Trash entry (``entities:purge``)
- ``GET  /entities/{id}/purge``               — that entity's purge job (``entities:purge``)
- ``POST /entities/trash/empty/preview``      — count and a signed token (``entities:purge``)
- ``POST /entities/trash/empty``              — execute with the token (``entities:purge``)
- ``POST /entities/{id}/erase``               — erasure: bypass Trash, purge now (``entities:purge``)

Trash is read from ``GSI_TRASH`` (one bounded query per shard), not from search: it
is authoritative and needs no projection. With ``?q=`` it is read from the minimal
search documents Trash keeps (name, status, ``purge_at``); a restored or claimed entity
still lagging in the index is dropped by the authoritative ``CORE`` re-read, and an
unavailable index is ``503 SEARCH_UNAVAILABLE`` (the unqueried list still works). A purge is claimed here (``CORE`` to
``purging`` plus the job row, one transaction) and run by the purge worker, which
is started asynchronously; the job resumer starts it anyway if that invoke is lost.

Every literal route here registers before the dynamic ``/entities/<entity_id>``
routes (see ``api/handler.py``).
"""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools.event_handler.exceptions import (
    BadRequestError,
    NotFoundError,
    ServiceError,
)
from domain import write_errors as we
from domain.events import EntityRestored, entity_updated
from domain.write_errors import EntityWriteError
from handler import app, logger, tracer
from infra.cursors import CursorError, decode_cursor, encode_cursor
from infra.identity_repository import (
    PURGE_REASON_ERASURE,
    PURGE_REASON_PERMANENT_DELETE,
    IdentityRepository,
)
from infra.repositories import SYSTEM_TENANT_ID, EntityRepository
from infra.search_gateway import SearchUnavailableError, search_trash
from routes._provenance import activity_context

from models import EntityDetailResponse
from shared_utilities import error_response, get_current_context, json_response
from shared_utilities.exceptions import ConflictError

_repository = EntityRepository()
_identity = IdentityRepository()

_PAGE_DEFAULT, _PAGE_MAX = 50, 100
#: How long an Empty trash preview stays valid.
EMPTY_TOKEN_SECONDS = 300
_PURGE_FUNCTION_ENV = "ENTITY_PURGE_FUNCTION_NAME"

_lambda: Any = None


def _start_worker(payload: dict[str, Any]) -> bool:
    """Start the purge worker without waiting; ``False`` if it could not be started.

    For a claimed purge that is harmless (the job resumer starts it); Empty trash
    has claimed nothing yet, so its route reports the failure instead.
    """
    global _lambda  # noqa: PLW0603
    name = os.environ.get(_PURGE_FUNCTION_ENV, "")
    if not name:
        logger.warning("purge worker not configured")
        return False
    try:
        _lambda = _lambda or boto3.client("lambda")
        _lambda.invoke(FunctionName=name, InvocationType="Event", Payload=json.dumps(payload))
    except Exception:  # noqa: BLE001 - reported to the caller where it matters
        logger.warning("purge worker start failed", exc_info=True)
        return False
    return True


def _principal(ctx) -> dict[str, str]:
    return {"type": str(getattr(ctx, "principal_type", "") or "user"), "id": str(ctx.user_id or "")}


# ----------------------------------------------------------------------
# List
# ----------------------------------------------------------------------


_TRASH_QUERY_MAX = 200


@app.get("/entities/trash")
@tracer.capture_method
def list_trash():
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    try:
        page_size = min(max(int(params.get("pageSize") or _PAGE_DEFAULT), 1), _PAGE_MAX)
    except ValueError as exc:
        raise BadRequestError("pageSize must be an integer") from exc
    query = (params.get("q") or "").strip()
    if len(query) > _TRASH_QUERY_MAX:
        raise BadRequestError(f"q must be at most {_TRASH_QUERY_MAX} characters")
    # The query is part of the binding, so a cursor from one search cannot page another.
    binding = {"r": "trash", "t": ctx.tenant_id, "u": ctx.user_id}
    if query:
        binding["q"] = query
    try:
        position = decode_cursor(params.get("cursor"), binding=binding)
    except CursorError as exc:
        raise BadRequestError(str(exc)) from exc

    if query:
        try:
            docs, next_after = search_trash(
                ctx.tenant_id, query=query, limit=page_size, cursor=position
            )
        except SearchUnavailableError:
            logger.warning("trash search unavailable", extra={"tenant_id": ctx.tenant_id})
            return error_response(
                status_code=503,
                code="SEARCH_UNAVAILABLE",
                message="Trash search is temporarily unavailable; retry shortly",
            )
        ids = [str(d.get("entity_id") or "") for d in docs]
        next_cursor = encode_cursor(next_after, binding=binding)
    else:
        after = str(position[0]) if position else None
        keys = _repository.list_trash(ctx.tenant_id, limit=page_size + 1, after=after)
        page, more = keys[:page_size], len(keys) > page_size
        ids = [k.split("#", 1)[1] for k in page]
        next_cursor = encode_cursor([page[-1]], binding=binding) if more and page else None

    cores = _repository.batch_get(ctx.tenant_id, [i for i in ids if i])
    items = []
    for entity_id in ids:
        core = cores.get(entity_id)
        if core is None or core.get("status") != "deleted":
            continue  # restored, claimed or purged since the index was read
        items.append(EntityDetailResponse.from_item(core).model_dump(by_alias=True))
    return json_response(data={"items": items, "nextCursor": next_cursor})


# ----------------------------------------------------------------------
# Restore
# ----------------------------------------------------------------------


@app.post("/entities/<entity_id>/restore")
@tracer.capture_method
def restore_entity(entity_id: str):
    """Restore a Trash entry. 409 ``NOT_IN_TRASH`` if it is not in Trash,
    ``ENTITY_TYPE_UNAVAILABLE`` if its entity type was withdrawn."""
    ctx = get_current_context()
    core = _repository.get(ctx.tenant_id, entity_id, with_metadata=False)
    if core is None:
        raise NotFoundError(f"Entity '{entity_id}' not found")
    if not _type_available(ctx.tenant_id, str(core.get("entity_type_id") or "")):
        raise EntityWriteError(
            we.ENTITY_TYPE_UNAVAILABLE,
            entity_id,
            details={"entityTypeId": core.get("entity_type_id")},
        )
    restored = _repository.restore(
        ctx.tenant_id,
        entity_id,
        ctx=activity_context(ctx),
        # EntityUpdated rebuilds search, embedding, read-plane display and the graph
        # vertex; EntityRestored is the audit record.
        event_for=lambda after: [
            entity_updated(ctx.tenant_id, after, ctx.user_id),
            EntityRestored(entity_id=entity_id, tenant_id=ctx.tenant_id, performed_by=ctx.user_id),
        ],
    )
    if restored is None:
        raise NotFoundError(f"Entity '{entity_id}' not found")
    _repair_graph_links(ctx.tenant_id, entity_id)
    return json_response(EntityDetailResponse.from_item(restored))


def _type_available(tenant_id: str, entity_type_id: str) -> bool:
    if not entity_type_id:
        return False
    rows = _repository.list_entity_types(SYSTEM_TENANT_ID)
    if tenant_id != SYSTEM_TENANT_ID:
        rows = rows + _repository.list_entity_types(tenant_id)
    return any(str(r.get("entity_type_id") or "") == entity_type_id for r in rows)


def _repair_graph_links(tenant_id: str, entity_id: str) -> None:
    """Re-project the entity's retained links into the graph (projection repair).

    Trash removed the graph vertex with its edges; the links themselves stayed. The
    link events are re-sent (they are idempotent MERGEs) without Activity, because
    nothing about the links changed. Best effort: a failure leaves the graph short
    of edges until the next change to them, and is logged.
    """
    from domain.events import AssetRelationshipCreated, RelationshipCreated

    from shared_utilities.events import outbox_entry, put_outbox_entries

    try:
        entries = []
        for row in _repository.list_relationships(tenant_id, entity_id):
            rid = str(row.get("relationship_id") or "")
            if row.get("source_type") == "asset":
                event = AssetRelationshipCreated(
                    relationship_id=rid,
                    tenant_id=tenant_id,
                    asset_id=str(row.get("source_id") or ""),
                    entity_id=str(row.get("target_id") or ""),
                    relationship_type=str(row.get("relationship_type") or ""),
                )
            else:
                event = RelationshipCreated(
                    relationship_id=rid,
                    tenant_id=tenant_id,
                    source_id=str(row.get("source_id") or ""),
                    target_id=str(row.get("target_id") or ""),
                    relationship_type=str(row.get("relationship_type") or ""),
                )
            entries.append(
                outbox_entry(event, event_id=f"restore:{entity_id}:{rid}", tenant_id=tenant_id)
            )
        if entries:
            put_outbox_entries(entries)
    except Exception:  # noqa: BLE001 - projection repair; the restore committed
        logger.warning(
            "restore: graph link repair failed", extra={"entity_id": entity_id}, exc_info=True
        )


# ----------------------------------------------------------------------
# Permanent delete
# ----------------------------------------------------------------------


@app.post("/entities/<entity_id>/purge")
@tracer.capture_method
def purge_entity(entity_id: str):
    """Permanently delete a Trash entry. 202; 409 ``NOT_IN_TRASH`` unless it is in Trash.

    Idempotent: a repeat while the purge runs answers 202 with the same job.
    """
    ctx = get_current_context()
    job = _identity.get_erasure_record(ctx.tenant_id, entity_id)
    if job is None:
        core = _repository.get(ctx.tenant_id, entity_id, with_metadata=False)
        if core is None:
            raise NotFoundError(f"Entity '{entity_id}' not found")
        claimed = _repository.claim_purge(
            ctx.tenant_id,
            entity_id,
            ctx=activity_context(ctx),
            job=_identity.purge_job_item(
                ctx.tenant_id,
                entity_id,
                reason=PURGE_REASON_PERMANENT_DELETE,
                requested_by=_principal(ctx),
            ),
            from_trash=True,
        )
        if not claimed:
            job = _identity.get_erasure_record(ctx.tenant_id, entity_id)
            if job is None:
                raise EntityWriteError(we.NOT_IN_TRASH, entity_id)
    _start_worker({"action": "purge-run", "tenantId": ctx.tenant_id, "entityId": entity_id})
    return json_response(
        data=_job_view(_identity.get_erasure_record(ctx.tenant_id, entity_id) or {}),
        status_code=202,
    )


@app.post("/entities/<entity_id>/erase")
@tracer.capture_method
def erase_entity(entity_id: str):
    """Erase an entity now, from any state. 202 with the job.

    Erasure bypasses Trash and cannot be restored, so the body must repeat the
    entity's name (``{"confirmName": ...}``); a caller who did not read it gets 400.
    Idempotent: a repeat answers 202 with the same job.
    """
    ctx = get_current_context()
    job = _identity.get_erasure_record(ctx.tenant_id, entity_id)
    if job is None:
        core = _repository.get(ctx.tenant_id, entity_id, with_metadata=False)
        if core is None:
            raise NotFoundError(f"Entity '{entity_id}' not found")
        body = app.current_event.json_body or {}
        given = body.get("confirmName") if isinstance(body, dict) else None
        if not isinstance(given, str) or given.strip() != str(core.get("name") or "").strip():
            raise BadRequestError("confirmName must repeat the entity's name exactly")
        claimed = _repository.claim_purge(
            ctx.tenant_id,
            entity_id,
            ctx=activity_context(ctx),
            job=_identity.purge_job_item(
                ctx.tenant_id,
                entity_id,
                reason=PURGE_REASON_ERASURE,
                requested_by=_principal(ctx),
            ),
            from_trash=False,
        )
        if not claimed and _identity.get_erasure_record(ctx.tenant_id, entity_id) is None:
            raise EntityWriteError(we.ENTITY_PURGING, entity_id)
    _start_worker({"action": "purge-run", "tenantId": ctx.tenant_id, "entityId": entity_id})
    return json_response(
        data=_job_view(_identity.get_erasure_record(ctx.tenant_id, entity_id) or {}),
        status_code=202,
    )


@app.get("/entities/<entity_id>/purge")
@tracer.capture_method
def get_purge_job(entity_id: str):
    ctx = get_current_context()
    job = _identity.get_erasure_record(ctx.tenant_id, entity_id)
    if job is None:
        raise NotFoundError(f"no purge job for entity '{entity_id}'")
    return json_response(data=_job_view(job))


def _job_view(job: dict[str, Any]) -> dict[str, Any]:
    """The tombstone as the API shows it: ids, reason, state, counts and times only."""

    def plain(value):
        return int(value) if hasattr(value, "to_integral_value") else value

    return {
        "entityId": job.get("entity_id"),
        "reason": job.get("reason"),
        "status": job.get("status"),
        "completedSteps": list(job.get("completed_steps") or []),
        "stepCounts": {k: plain(v) for k, v in (job.get("step_counts") or {}).items()},
        "startedAt": job.get("started_at"),
        "updatedAt": job.get("updated_at"),
        "completedAt": job.get("completed_at"),
    }


# ----------------------------------------------------------------------
# Empty trash
# ----------------------------------------------------------------------


def _empty_binding(ctx) -> dict[str, Any]:
    return {"r": "empty-trash", "t": ctx.tenant_id, "u": ctx.user_id}


@app.post("/entities/trash/empty/preview")
@tracer.capture_method
def preview_empty_trash():
    """How many entries Empty trash would purge, and a token that confirms exactly that.

    The token binds tenant, actor, the last Trash entry now present, the count and an
    expiry, so Empty trash purges exactly what this preview counted: entries trashed
    after it are not included. ``asOf`` is the time of the preview (ISO), which is what
    the confirmation names. ``latestPurgeAt`` is the furthest scheduled purge among the
    counted entries (``null`` when Trash is empty); it is NOT the snapshot time.
    """
    ctx = get_current_context()
    count, cutoff = _repository.count_trash(ctx.tenant_id, until="~")
    now = time.time()
    expires = int(now) + EMPTY_TOKEN_SECONDS
    token = encode_cursor([cutoff, count, expires], binding=_empty_binding(ctx)) if count else None
    # The sort key is ``{purge_at}#{entity_id}``.
    latest_purge_at = cutoff.split("#", 1)[0] if count and cutoff else None
    as_of = datetime.fromtimestamp(now, UTC).isoformat().replace("+00:00", "Z")
    return json_response(
        data={
            "count": count,
            "token": token,
            "expiresAt": expires,
            "asOf": as_of,
            "latestPurgeAt": latest_purge_at,
        }
    )


@app.post("/entities/trash/empty")
@tracer.capture_method
def empty_trash():
    """Purge what the preview counted. 202; 409 ``TRASH_CHANGED`` if Trash changed."""
    ctx = get_current_context()
    body = app.current_event.json_body or {}
    token = body.get("token") if isinstance(body, dict) else None
    if not isinstance(token, str) or not token:
        raise BadRequestError("token is required: call POST /entities/trash/empty/preview first")
    try:
        position = decode_cursor(token, binding=_empty_binding(ctx))
        cutoff, count, expires = str(position[0]), int(position[1]), int(position[2])
    except (CursorError, IndexError, TypeError, ValueError) as exc:
        raise BadRequestError("the token is invalid or was issued to someone else") from exc
    if time.time() > expires:
        raise ConflictError("the preview has expired; preview again")
    current, _ = _repository.count_trash(ctx.tenant_id, until=cutoff)
    if current != count:
        raise EntityWriteError(
            we.TRASH_CHANGED, "trash", details={"previewed": count, "now": current}
        )
    started = _start_worker(
        {
            "action": "empty-trash",
            "tenantId": ctx.tenant_id,
            "until": cutoff,
            "requestedBy": _principal(ctx),
        }
    )
    if not started:
        raise ServiceError(503, "Empty trash could not be started; nothing was purged, retry")
    return json_response(data={"count": count, "status": "started"}, status_code=202)
