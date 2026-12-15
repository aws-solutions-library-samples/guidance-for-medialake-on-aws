"""Read-plane projector worker — SQS batch processor + direct-invoke rebuild.

Consumes the entity/relationship/schema/asset event families (via
EventBridge → SQS) and maintains the two entity-page read-plane projections
(relationship documents in the tenant's ``entities`` content index) so page
sections render from one query each with no per-row hydration.

Rebuild: a DIRECT Lambda invoke with payload
``{"rebuild": {"tenant_id": "..."}}`` (not SQS-shaped — routed before the
batch processor) re-projects the tenant's full read plane from the forward
``REL#`` rows:

    aws lambda invoke --function-name <prefix>-<env>-projectreadplanefn \\
        --payload '{"rebuild": {"tenant_id": "<tenant>"}}' /dev/stdout

Reconcile: a direct invoke with ``{"reconcile_primary_assets": {"tenant_id":
"..."}}`` sweeps the tenant's ``primary_asset_id`` bookkeeping — assigning
absent primaries where live asset links exist, and re-pointing primaries whose
asset is dead or no longer linked (the repair for the best-effort event hooks;
see ``logic.reconcile_primary_assets``).
"""

import json
from typing import Any

try:
    import logic  # Lambda runtime: the handler's directory is the import root
except ModuleNotFoundError:  # tests import as a package (backend/src/entities on path)
    from workers.project_read_plane import logic
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware
from shared_utilities.tenant_index import is_index_not_found

logger = Logger()
tracer = Tracer()
metrics = Metrics()

processor = BatchProcessor(event_type=EventType.SQS)


def record_handler(record: SQSRecord) -> None:
    """Process a single SQS record containing an EventBridge envelope."""
    envelope = json.loads(record.body)
    event_id = envelope.get("id", "unknown")
    detail_type = envelope.get("detail-type")
    detail = envelope.get("detail") or {}
    tenant_id = detail.get("tenant_id")

    if not tenant_id:
        raise ValueError(f"Missing tenant identifier in event {event_id}")

    try:
        logic.process_event(event_id, tenant_id, detail_type, detail)
    except Exception as exc:  # noqa: BLE001 - re-raised unless the tenant's erasure removed the index
        if not (is_index_not_found(exc) and logic.tenant_erasing(tenant_id)):
            raise
        # The tenant's index went with its erasure (the Indexes domain deletes it only
        # after the entities erasure has acknowledged, so the lifecycle row is already
        # ``deleted``). Nothing is left to project: no retry, no error. A missing index
        # for a tenant that is not being erased still raises and reaches the DLQ.
        logger.info(
            "Index is gone because the tenant is erased; dropping the read-plane event",
            extra={"tenant_id": tenant_id, "event_id": event_id, "detail_type": detail_type},
        )


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Lambda handler — direct-invoke branches (rebuild / reconcile), else SQS batch."""
    if isinstance(event, dict) and "rebuild" in event:
        return logic.rebuild(event["rebuild"] or {})
    if isinstance(event, dict) and "reconcile_primary_assets" in event:
        return logic.reconcile_primary_assets(event["reconcile_primary_assets"] or {})
    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
