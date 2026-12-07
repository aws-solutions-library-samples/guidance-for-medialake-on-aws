"""GET /entity-views/<entity_type_id>/versions — the version history behind rollback.

The side panel's history section. One bounded query over
``SK begins_with VIEW#{type}#VERSION#``, newest first, **bodies excluded**.

## Why the bodies are stripped and the history is not

A VERSION row stores its definition verbatim and forever (the design accepts unbounded
retention), so returning them would make this read grow with a type's whole authoring
history in order to render a list of dates. The panel shows who published what and when,
and offers a rollback target — none of which needs a body. The body is read server-side by
``POST .../rollback``, which is the only thing that acts on it.

## Newest first, and the current one is marked

Rollback re-promotes a prior version WITHOUT minting a new one, so the ACTIVE pointer's
``version`` can be any number in this list — not necessarily the highest. ``isCurrent`` is
therefore computed against the live pointer rather than assumed to be the maximum, because
after one rollback the two answers differ and the panel would offer "roll back" to the
version the reader is already being served.

"""

import rbac
from handler import app, tracer
from infra.views_repository import ViewsRepository
from routes.definition_gate import readable_partition_for_request

from models import ViewVersionResponse
from shared_utilities import json_response

_repository = ViewsRepository()


@app.get("/entity-views/<entity_type_id>/versions")
@tracer.capture_method
def list_versions(entity_type_id: str):
    """Return this type's published versions, newest first, without their bodies."""
    ctx = rbac.require_any_permission(*rbac.READ_PERMISSIONS)
    partition_tenant_id = readable_partition_for_request(ctx.tenant_id)

    active = _repository.get_active(partition_tenant_id, entity_type_id)
    current_version = (active or {}).get("version")

    rows = _repository.list_versions(partition_tenant_id, entity_type_id)
    items = [
        ViewVersionResponse.from_row(row, current_version=current_version).model_dump(by_alias=True)
        for row in sorted(rows, key=_version_key, reverse=True)
    ]
    return json_response({"entityTypeId": entity_type_id, "items": items, "count": len(items)})


def _version_key(row: dict) -> int:
    """Sortable version number; 0 for a hand-seeded row that carries none.

    A bare ``int()`` would fail the whole history read to order a list, and an operator
    reaching for rollback is usually already having a bad day.
    """
    try:
        return int(row.get("version"))
    except (TypeError, ValueError):
        return 0
