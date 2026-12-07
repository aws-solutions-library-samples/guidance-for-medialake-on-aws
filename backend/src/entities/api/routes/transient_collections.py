"""Transient face collections owned by the entities domain.

``POST   /entities/faces/transient-collections``                 open (or touch) one
``DELETE /entities/faces/transient-collections/{collectionId}``  delete one

Service principals only, capability ``entities.faces:resolve``, and the tenant's effective
face mode must be ``hour_only`` or ``persistent``. The id always carries the caller's
tenant hash; the collection is registered for teardown right after ``CreateCollection``
(``infra/transient_collections.py``), and ``DELETE`` and the sweeper's hour-aware rule
deregister it.

"""

from __future__ import annotations

from typing import Any, Literal

from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.face_collection import CollectionIdError
from domain.face_settings import FACES_HOUR_ONLY
from handler import app, logger, tracer
from infra import transient_collections as transient
from pydantic import Field
from routes.face_settings import require_face_mode

from models import IdentityAuthorization
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import ForbiddenError, MediaLakeError, ValidationError
from shared_utilities.models import BaseRequest


class TransientCollectionRequest(BaseRequest):
    """Body for ``POST /entities/faces/transient-collections``."""

    scope: Literal["hour", "run"]
    key: str = Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")
    authorization: IdentityAuthorization


class TransientKeyTakenError(MediaLakeError):
    """409: the derived id is held by another tenant's row; no id is returned."""

    def __init__(self) -> None:
        super().__init__(
            "this transient collection key cannot be used [TRANSIENT_KEY_TAKEN]",
            error_code="TRANSIENT_KEY_TAKEN",
            status_code=409,
        )


class TransientCollectionBusyError(MediaLakeError):
    """409: the collection is being deleted; open (or delete) it again after a moment."""

    def __init__(self) -> None:
        super().__init__(
            "this transient collection is being deleted; retry [TRANSIENT_COLLECTION_BUSY]",
            error_code="TRANSIENT_COLLECTION_BUSY",
            status_code=409,
        )


def _require_service() -> Any:
    ctx = get_current_context()
    if not getattr(ctx, "is_service", False):
        raise ForbiddenError("transient face collections are opened by pipeline services only")
    return ctx


@app.post("/entities/faces/transient-collections")
@tracer.capture_method
def open_transient_collection():
    """Create or touch the caller's hour- or run-scoped face collection."""
    ctx = _require_service()
    req = parse_request_body(app, TransientCollectionRequest)
    require_face_mode(ctx, FACES_HOUR_ONLY)
    try:
        result = transient.open_collection(ctx.tenant_id, req.scope, req.key)
    except CollectionIdError as exc:
        raise ValidationError(str(exc)) from exc
    except transient.TransientKeyTaken as exc:
        raise TransientKeyTakenError() from exc
    except transient.TransientCollectionBusy as exc:
        raise TransientCollectionBusyError() from exc
    logger.info(
        "Transient face collection opened",
        extra={
            "tenant_id": ctx.tenant_id,
            "scope": req.scope,
            "collection_created": result["created"],
        },
    )
    return json_response(result)


@app.delete("/entities/faces/transient-collections/<collection_id>")
@tracer.capture_method
def delete_transient_collection(collection_id: str):
    """Delete the caller's transient collection; another tenant's is a 404."""
    ctx = _require_service()
    # No face-mode check: a tenant that switched faces off must still be able to clean up.
    try:
        existed = transient.close_collection(ctx.tenant_id, collection_id)
    except transient.TransientCollectionNotFound as exc:
        raise NotFoundError(f"transient face collection {collection_id} not found") from exc
    except transient.TransientCollectionBusy as exc:
        raise TransientCollectionBusyError() from exc
    return json_response({"collectionId": collection_id, "deleted": existed})
