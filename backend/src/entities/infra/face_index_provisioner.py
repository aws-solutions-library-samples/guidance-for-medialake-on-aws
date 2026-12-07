"""Face-index provisioning — ONE implementation, four callers.

``ensure_index`` is what the lazy attach-time backstop, the platform create route, the
``TenantCreated`` worker and the deploy-time seed all call. It exists as a module rather
than a route helper because the sequence has to be identical everywhere — a second copy
is how two paths drift on *which* row gets registered for teardown.

The sequence, and why each step is where it is:

1. **Claim** the registry row with a conditional put (default) or a row+counter
   transaction (custom). Losers poll; a lapsed claim is taken over.
2. **CreateCollection** — already-exists is success (the adapter falls back to
   ``DescribeCollection``).
3. **Model-version check** for a custom index: it must match the tenant default's, or
   the claim is rolled back and the request refused. This is what makes similarity
   scores comparable across a tenant's indexes and lets ``identify`` merge without
   any cross-version logic.
4. **Register** with the runtime-resource registry BEFORE activation: the collection
   provably exists now, whereas the activate write can fail — and a registration
   placed after it would never run, leaving a billed resource nothing can find.
5. **Activate** the row.

"""

from __future__ import annotations

import os
import time
from typing import Any

from aws_lambda_powertools import Logger
from domain.face_collection import (
    CLAIM_LEASE_SECONDS,
    DEFAULT_INDEX_SLUG,
    MAX_CUSTOM_FACE_INDEXES,
    CollectionIdError,
    build_custom_collection_id,
    build_tenant_collection_id,
)

from .identity_repository import IdentityRepository
from .rekognition import RekognitionClient, environment, resource_prefix

logger = Logger(child=True)

_identity = IdentityRepository()
_rekognition = RekognitionClient()

#: How long a loser of the provisioning race waits for the winner. Short: the winner's
#: only remaining work is one ``CreateCollection`` call. Waiting longer would burn the
#: caller's Lambda budget on a race that has already been decided.
CLAIM_POLL_ATTEMPTS = 10
CLAIM_POLL_SECONDS = 0.5

ACTIVE = "active"
PROVISIONING = "provisioning"

_SYSTEM_ACTOR = {"principal": "system", "principal_type": "system"}


class ModelVersionMismatchError(RuntimeError):
    """A custom index came up on a different face model than the tenant default."""

    def __init__(self, *, index_slug: str, got: str, expected: str):
        self.index_slug = index_slug
        self.got = got
        self.expected = expected
        super().__init__(
            f"face index {index_slug!r} was created on face model {got!r} but the tenant's "
            f"default index is on {expected!r}; similarity scores would not be comparable "
            "across the tenant's indexes. Re-create the default index first."
        )


def default_collection_id(tenant_id: str) -> str:
    return build_tenant_collection_id(resource_prefix(), environment(), tenant_id)


def custom_collection_id(tenant_id: str, index_slug: str) -> str:
    return build_custom_collection_id(resource_prefix(), environment(), tenant_id, index_slug)


def ensure_index(
    tenant_id: str,
    *,
    index_slug: str = DEFAULT_INDEX_SLUG,
    display_name: str = "",
    searchable: bool = True,
    created_by: dict[str, str] | None = None,
    max_custom: int = MAX_CUSTOM_FACE_INDEXES,
) -> dict[str, Any]:
    """Return an ACTIVE index row, creating the collection if necessary.

    Raises:
        CollectionIdError: the slug or tenant id cannot be made into a legal id.
        FaceIndexConflictError / FaceIndexCapError: custom-index claim refused.
        ModelVersionMismatchError: custom index on a different model than the default.
        RuntimeError: the winner of the race did not finish inside the poll budget.
    """
    is_default = index_slug == DEFAULT_INDEX_SLUG
    collection_id = (
        default_collection_id(tenant_id)
        if is_default
        else custom_collection_id(tenant_id, index_slug)
    )

    row = _identity.get_collection(tenant_id, collection_id)
    if row is not None and row.get("status") == ACTIVE:
        return row

    claimed: dict[str, Any] | None
    if row is not None and row.get("status") == PROVISIONING:
        # Somebody claimed it. Either they are still working (poll) or they died
        # (lease lapsed → take it over and finish the job ourselves).
        claimed = _identity.take_over_stale_claim(
            tenant_id, collection_id, lease_seconds=CLAIM_LEASE_SECONDS
        )
        if claimed is None:
            return _await_active(tenant_id, collection_id)
        logger.warning(
            "Took over a stale face-index provisioning claim",
            extra={"collection_id": collection_id, "tenant_id": tenant_id},
        )
    elif is_default:
        claimed = _identity.claim_collection(
            tenant_id,
            collection_id,
            display_name=display_name,
            searchable=searchable,
            created_by=created_by or _SYSTEM_ACTOR,
        )
        if claimed is None:
            return _await_active(tenant_id, collection_id)
    else:
        default_row = _identity.get_collection(tenant_id, default_collection_id(tenant_id))
        if default_row is None or default_row.get("status") != ACTIVE:
            # A custom index on a tenant with no default is a tenant nobody can enroll
            # into by default. Provision the default first (idempotent) and retry.
            ensure_index(tenant_id, created_by=_SYSTEM_ACTOR)
        claimed = _identity.claim_custom_collection(
            tenant_id,
            collection_id,
            default_collection_id=default_collection_id(tenant_id),
            index_slug=index_slug,
            display_name=display_name,
            searchable=searchable,
            created_by=created_by or _SYSTEM_ACTOR,
            max_custom=max_custom,
        )

    logger.info(
        "Provisioning a face index",
        extra={"collection_id": collection_id, "tenant_id": tenant_id, "index_slug": index_slug},
    )
    created = _rekognition.create_collection(collection_id)
    model_version = str(created.get("face_model_version") or "")

    if not is_default:
        default_row = _identity.get_collection(tenant_id, default_collection_id(tenant_id)) or {}
        expected = str(default_row.get("face_model_version") or "")
        if expected and model_version and model_version != expected:
            # Roll the claim back BEFORE raising so the slug and the cap slot are free
            # again. The Rekognition collection itself is left for the sweeper: this
            # role deliberately holds no DeleteCollection.
            _identity.rollback_claim(
                tenant_id, collection_id, default_collection_id=default_collection_id(tenant_id)
            )
            _register_for_teardown(tenant_id, collection_id, arn=str(created.get("arn") or ""))
            raise ModelVersionMismatchError(
                index_slug=index_slug, got=model_version, expected=expected
            )

    _register_for_teardown(tenant_id, collection_id, arn=str(created.get("arn") or ""))
    _identity.activate_collection(
        tenant_id,
        collection_id,
        face_model_version=model_version,
        arn=str(created.get("arn") or ""),
    )
    return {
        **claimed,
        "status": ACTIVE,
        "face_model_version": model_version,
        "arn": created.get("arn", ""),
    }


def reconcile_registration(tenant_id: str, row: dict[str, Any]) -> bool:
    """Re-register an ACTIVE index's teardown row. Returns True if written.

    Registration is best-effort at create time; this is the sweep's repair. Idempotent:
    the registry's ``register`` is a put on a deterministic key.
    """
    table_name = os.environ.get("ENTITIES_CONTROL_TABLE_NAME", "")
    if not table_name or row.get("status") != ACTIVE:
        return False
    try:
        from shared_utilities.runtime_registry import (  # noqa: PLC0415
            ResourceType,
            RuntimeResourceRegistry,
        )

        registry = RuntimeResourceRegistry(table_name=table_name)
        # ``register`` is a put on a deterministic key, so re-registering an already
        # registered index is a no-op write — there is no read API and none is needed.
        registry.register(
            tenant_id=tenant_id,
            service="entities",
            resource_type=ResourceType.REKOGNITION_COLLECTION,
            physical_id=str(row["collection_id"]),
            arn=str(row.get("arn") or ""),
            parent_entity_id=tenant_id,
        )
        return True
    except Exception:  # noqa: BLE001 — a repair must never fail the sweep
        logger.exception(
            "Could not reconcile a face index's teardown registration",
            extra={"collection_id": row.get("collection_id"), "tenant_id": tenant_id},
        )
        return False


def _register_for_teardown(tenant_id: str, collection_id: str, *, arn: str) -> None:
    """Record the collection so the DeprovisionStack sweeper deletes it.

    A Rekognition collection is created by application code, is account-level, and
    is BILLED for the face vectors it stores — so an orphan is a recurring charge,
    not inert residue. Best-effort: the collection is already usable and the sweep's
    :func:`reconcile_registration` re-attempts it.
    """
    table_name = os.environ.get("ENTITIES_CONTROL_TABLE_NAME", "")
    if not table_name:
        return
    try:
        from shared_utilities.runtime_registry import (  # noqa: PLC0415
            ResourceType,
            RuntimeResourceRegistry,
        )

        RuntimeResourceRegistry(table_name=table_name).register(
            tenant_id=tenant_id,
            service="entities",
            resource_type=ResourceType.REKOGNITION_COLLECTION,
            physical_id=collection_id,
            arn=arn,
            parent_entity_id=tenant_id,
        )
    except Exception:  # noqa: BLE001 — registration must never fail the request
        logger.exception(
            "Could not record the face collection for teardown",
            extra={"collection_id": collection_id, "tenant_id": tenant_id},
        )


def _await_active(tenant_id: str, collection_id: str) -> dict[str, Any]:
    """Poll the winner's row until it flips to active."""
    for _ in range(CLAIM_POLL_ATTEMPTS):
        row = _identity.get_collection(tenant_id, collection_id)
        if row is not None and row.get("status") == ACTIVE:
            return row
        time.sleep(CLAIM_POLL_SECONDS)
    raise RuntimeError(
        f"face collection '{collection_id}' is still provisioning after "
        f"{CLAIM_POLL_ATTEMPTS * CLAIM_POLL_SECONDS:.0f}s. Retry — indexing before the "
        "collection's model version is recorded would store a vector whose similarity "
        "scores cannot be interpreted."
    )


__all__ = [
    "ACTIVE",
    "CLAIM_POLL_ATTEMPTS",
    "CLAIM_POLL_SECONDS",
    "PROVISIONING",
    "CollectionIdError",
    "ModelVersionMismatchError",
    "custom_collection_id",
    "default_collection_id",
    "ensure_index",
    "reconcile_registration",
]
