"""The entity write-operation registry.

One table names every write operation the batch API accepts, the single route that
performs the same change, and the permission both require. The batch handler checks
each operation against it before running anything; a parity test checks it against
the authorizer's route table, so a single route and its batch operation cannot drift
apart. Unknown operations fail closed.

This release's catalog. ``promoteMetadata``, ``rollbackMetadata``,
``promoteIdentity``, ``verifyIdentity``, ``trash``, ``restore``,
``addMatchExclusion`` and ``removeMatchExclusion`` follow without a schema break;
their single routes already exist.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final


@dataclass(frozen=True)
class OperationSpec:
    """One batch operation.

    Attributes:
        name: The operation's ``type`` on the wire.
        permission: What the caller must hold, the same as the single route's.
        route: ``(method, pattern)`` of the single route, in the authorizer's
            route-table form (``*`` for one path segment).
        versioned: Requires ``expectedVersion``: the operation changes ``CORE``
            and must not apply over a change the client has not seen.
        endpoints: Payload fields naming the entities the operation touches. Two
            operations sharing an endpoint run in request order.
    """

    name: str
    permission: str
    route: tuple[str, str]
    versioned: bool
    endpoints: tuple[str, ...]


OPERATIONS: Final[dict[str, OperationSpec]] = {
    spec.name: spec
    for spec in (
        OperationSpec("create", "entities:create", ("POST", "entities"), False, ()),
        OperationSpec(
            "updateCore", "entities:update", ("PATCH", "entities/*"), True, ("entityId",)
        ),
        OperationSpec(
            "addRelationship",
            "entities:link",
            ("POST", "entities/*/relationships"),
            False,
            ("entityId", "targetEntityId"),
        ),
        OperationSpec(
            "removeRelationship",
            "entities:link",
            ("DELETE", "entities/*/relationships/*"),
            False,
            ("entityId",),
        ),
        OperationSpec(
            "addAssetRelationship",
            "entities:link",
            ("POST", "entities/assets/*/relationships"),
            False,
            ("targetEntityId",),
        ),
        OperationSpec(
            "setPrimaryAsset",
            "entities:update",
            ("PUT", "entities/*/primary-asset"),
            True,
            ("entityId",),
        ),
        OperationSpec(
            "addEvidence",
            "entities.evidence:attach",
            ("POST", "entities/*/evidence"),
            False,
            ("entityId",),
        ),
        OperationSpec(
            "removeEvidence",
            "entities.evidence:remove",
            ("DELETE", "entities/*/evidence/*/*"),
            False,
            ("entityId",),
        ),
        OperationSpec(
            "writeMetadata",
            "entities:update",
            ("PATCH", "entities/*/metadata"),
            False,
            ("entityId",),
        ),
    )
}

#: Every batch also needs this at the edge (``POST /entities/batch``).
BATCH_EDGE_PERMISSION: Final[str] = "entities:update"


def spec_for(name: str) -> OperationSpec | None:
    """The operation's spec, or ``None`` for an unknown operation (refused)."""
    return OPERATIONS.get(name)
