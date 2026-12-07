"""``GET /entities/face-collection`` — resolve the caller's tenant collection.

This route exists because a pipeline node cannot read another service's table.
``face-suggest`` 1.0.0 needs the collection id to call ``SearchFacesByImage``, and the
only way it can get one is to ask the service that owns the registry. It must not
re-derive the id: the registry row is the authoritative mapping, and a node computing
the id itself would silently diverge the moment the derivation changed.

**"Does not exist yet" is not an error.** Before eager provisioning
 a tenant with no enrolled faces had an id and no collection,
and this route answered ``exists: false`` so the caller could skip the search. With
eager provisioning the default index exists from tenant creation, so ``exists`` is now
almost always ``true`` and the search runs against an empty collection (no matches, no
error). The ``false`` branch stays for the deployment window before the seed has run,
and for deployments with enrollment off.

**Provisioning lives in :mod:`infra.face_index_provisioner`**, not here.
:func:`ensure_collection` is kept as the attach route's entry point and delegates to
``ensure_index`` — one implementation for the lazy backstop, the platform create route,
the ``TenantCreated`` worker and the deploy seed. Provisioning is idempotent by
construction: the caller claims the registry row with a conditional put, only the
winner calls ``CreateCollection``, losers poll, and a lapsed claim is taken over.

Registered before ``get_entity`` in ``handler.py``: both are two-segment GET routes,
Powertools matches on first registration, and ``/entities/<entity_id>`` would
otherwise swallow ``/entities/face-collection`` and look up an entity called
"face-collection".

"""

from typing import Any

from domain.face_collection import CollectionIdError
from handler import app, tracer
from infra import face_index_provisioner as provisioner
from infra.identity_repository import IdentityRepository

from models import FaceCollectionResponse
from shared_utilities import (
    ENV_FACES_ENABLED,
    ENV_FACES_ENROLLMENT_ENABLED,
    feature_enabled,
    get_current_context,
    json_response,
)
from shared_utilities.exceptions import ValidationError

_identity = IdentityRepository()

_ACTIVE = "active"


@app.get("/entities/face-collection")
@tracer.capture_method
def get_face_collection():
    """The caller's tenant DEFAULT collection, whether or not it has been created yet."""
    ctx = get_current_context()
    collection_id = _collection_id(ctx.tenant_id)
    enrollment = feature_enabled(ENV_FACES_ENROLLMENT_ENABLED)
    row = _identity.get_collection(ctx.tenant_id, collection_id)
    index_count = len(_identity.list_collections(ctx.tenant_id))

    if row is None:
        return json_response(
            FaceCollectionResponse(
                collection_id=collection_id,
                exists=False,
                enrollment_enabled=enrollment,
                index_count=index_count,
            )
        )

    return json_response(
        FaceCollectionResponse(
            collection_id=collection_id,
            # A collection still `provisioning` is not searchable, so `exists` tracks
            # ACTIVE rather than row presence — otherwise a caller would search a
            # collection Rekognition has not finished creating.
            exists=str(row.get("status") or "") == _ACTIVE,
            enrollment_enabled=enrollment,
            status=str(row.get("status") or ""),
            face_model_version=str(row.get("face_model_version") or ""),
            face_count=int(row.get("face_count") or 0),
            created_at=str(row.get("created_at") or ""),
            index_count=index_count,
        )
    )


def ensure_collection(tenant_id: str) -> dict[str, Any]:
    """Return the tenant's ACTIVE default index row, creating the collection if necessary.

    The attach route's backstop. Eager provisioning normally gets here first; this path
    remains so a tenant created in the window before the seed ran — or one whose
    ``TenantCreated`` landed in the DLQ — still works the first time somebody names a
    face.

    Raises:
        ValidationError: faces are off for the deployment, or the tenant id cannot be
            made into a legal collection id.
        RuntimeError: the winner of the provisioning race did not finish inside the poll
            budget. Raised rather than proceeding: indexing into a collection whose
            model version is unknown would store a vector whose similarity scores
            cannot be interpreted later.
    """
    _collection_id(tenant_id)  # feature + id validation, with the route's error shape
    return provisioner.ensure_index(tenant_id)


def _collection_id(tenant_id: str) -> str:
    if not feature_enabled(ENV_FACES_ENABLED):
        raise ValidationError(
            "face recognition is not enabled in this deployment (faces.enabled is "
            "off), so there is no tenant face collection"
        )
    try:
        return provisioner.default_collection_id(tenant_id)
    except CollectionIdError as exc:
        raise ValidationError(str(exc)) from exc
