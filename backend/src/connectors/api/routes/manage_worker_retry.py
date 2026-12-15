"""``POST /connectors/{id}/asset-updates/retry``: ask a worker to retry its given-up updates.

A worker that gives up on updating an asset from its source's facts records the failure and
counts it in its ``stats``. This route asks it to try those again (the worker action
``asset_update_retry``) and passes its answer, ``{"requeued": n, "more": bool}``, through
unread. The platform does not look at the connector type: a worker that does not know the
action refuses it with its own status and code, and that refusal is passed on.
"""

from __future__ import annotations

from aws_lambda_powertools.metrics import MetricUnit
from infra.worker_dispatch import WorkerCallFailed, invoke_worker
from shared_utilities import error_response, get_current_context, json_response
from shared_utilities.exceptions import NotFoundError

from handler import app, logger, metrics, repository, tracer
from provisioning_guard import refuse_while_provisioning

#: The worker action this route runs. Fixed: the path never chooses an action.
ASSET_UPDATE_RETRY = "asset_update_retry"


@app.post("/connectors/<connector_id>/asset-updates/retry")
@tracer.capture_method
def retry_asset_updates(connector_id: str):
    """Ask the connector's worker to queue its given-up asset updates again."""
    ctx = get_current_context()
    metrics.add_metric(name="RetryAssetUpdates", unit=MetricUnit.Count, value=1)
    item = repository.get_connector(connector_id, ctx.tenant_id)
    if not item or item.get("status") == "deleted":
        raise NotFoundError(f"Connector {connector_id} not found")
    if (blocked := refuse_while_provisioning(item)) is not None:
        return blocked
    try:
        result = invoke_worker(item, ASSET_UPDATE_RETRY)
    except WorkerCallFailed as failure:
        return error_response(failure.status, failure.code, failure.message)
    if not isinstance(result, dict):
        return error_response(
            502, "WORKER_RESPONSE_INVALID", "The connector's worker answered no result"
        )
    logger.info(
        "Asset update retry requested",
        extra={"connector_id": connector_id, "by": ctx.user_id, "requeued": result.get("requeued")},
    )
    return json_response(result, convert_case=False)
