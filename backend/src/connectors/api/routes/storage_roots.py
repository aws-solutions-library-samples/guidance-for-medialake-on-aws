"""Storage-root snapshots: each connector's storage state as its lifecycle event states it.

The assets domain keeps its own projection of every connector's storage root, built from
the connector lifecycle events. An event published before that projection's subscription
exists (the managed intake connector is seeded while the assets stack may not be deployed
yet), or one that is lost, leaves the projection without the root. These routes let the
assets domain repair that from the source:

* ``GET /connectors/storage-roots`` lists every connector of the tenant, deleted ones
  included (a delete is a tombstone in the projection);
* ``GET /connectors/{id}/storage-root`` returns one.

Each item is ``{"detailType", "detail"}``: exactly the detail of the lifecycle event that
would describe the connector now (``ConnectorDeleted`` for a deleted one, otherwise
``ConnectorUpdated``), at the connector's current ``config_rev``. The consumer applies it
like the event, so a snapshot of a root it already holds at that revision changes nothing.
Credentials are not part of the detail.
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools.metrics import MetricUnit
from domain.lifecycle_events import storage_root_snapshot
from shared_utilities import get_current_context, json_response, paginated_response
from shared_utilities.exceptions import NotFoundError

from handler import app, logger, metrics, repository, tracer

#: Rows per DynamoDB page; the route walks every page (a tenant's connector count is small).
_PAGE = 100
#: A ceiling so a corrupt index cannot turn one request into an unbounded scan.
_MAX_PAGES = 50


@app.get("/connectors/storage-roots")
@tracer.capture_method
def list_storage_roots():
    """Every connector of the tenant as a storage-root snapshot, deleted ones included."""
    metrics.add_metric(name="ListStorageRootSnapshots", unit=MetricUnit.Count, value=1)
    tenant_id = get_current_context().tenant_id
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(_MAX_PAGES):
        page, cursor = repository.list_connectors(
            tenant_id=tenant_id, limit=_PAGE, next_token=cursor
        )
        items.extend(storage_root_snapshot(record) for record in page if record.get("SK") == "INFO")
        if not cursor:
            break
    else:
        logger.warning(
            "Storage-root snapshot list hit its page ceiling", extra={"tenant": tenant_id}
        )
    # The detail is a cross-domain event detail (snake_case, as on the bus); camelCasing it
    # would hand the consumer keys its event rule does not read.
    return paginated_response(
        items=items, next_cursor=None, page_size=len(items), convert_case=False
    )


@app.get("/connectors/<connector_id>/storage-root")
@tracer.capture_method
def get_storage_root(connector_id: str):
    """One connector as a storage-root snapshot (404 when the tenant has no such connector)."""
    metrics.add_metric(name="GetStorageRootSnapshot", unit=MetricUnit.Count, value=1)
    tenant_id = get_current_context().tenant_id
    record = repository.get_connector(connector_id, tenant_id)
    if not record or str(record.get("tenant_id") or tenant_id) != tenant_id:
        raise NotFoundError(f"Connector {connector_id} not found")
    return json_response(storage_root_snapshot(record), convert_case=False)


@app.get("/connectors/<connector_id>/copy-targets")
@tracer.capture_method
def get_copy_targets(connector_id: str):
    """The connectors that copy into this one, each with its own path in its bucket.

    The assets service asks before it records an asset's source from its copy tags: a
    tag naming a connector counts only for a key under that connector's registered path
    (:mod:`domain.copy_target`). 404 when the tenant has no such connector.
    """
    metrics.add_metric(name="GetCopyTargets", unit=MetricUnit.Count, value=1)
    tenant_id = get_current_context().tenant_id
    record = repository.get_connector(connector_id, tenant_id)
    if not record or str(record.get("tenant_id") or tenant_id) != tenant_id:
        raise NotFoundError(f"Connector {connector_id} not found")
    copiers, _rev = repository.copy_targets_registered(tenant_id, connector_id)
    return json_response(
        {
            "connectorId": connector_id,
            "copiers": [
                {"connectorId": copier, "prefix": prefix}
                for copier, prefix in sorted(copiers.items())
            ],
        },
        convert_case=False,
    )
