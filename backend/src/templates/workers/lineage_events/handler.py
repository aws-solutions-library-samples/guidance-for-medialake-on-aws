"""The liveness owner — the ONE module that records whether an imported resource lives.

This worker is exclusive on purpose. "Is this imported resource still there" is a
fact two places would answer differently the moment they disagreed about ordering, and
the surfaces that read it are the catalog badge and lineage provenance — the pair an
auditor compares. So exactly one consumer writes it, and it writes both projections in
one place:

* the per-resource ``LINEAGE#`` item, which is the reverse-direction record, and
* the ``IMPORTEDENTRY#`` aggregate's liveness set, which is what the catalog reads.

Three rules this handler exists to hold:

1. **The job item is never written.** A terminal job is immutable apart from its
   ``ttl``. A deletion arriving months later must not rewrite what the
   import did — the import *did* create the resource, and that stays true after the
   tenant deletes it. This is also what keeps the retry predicate honest: it reads
   ``create_status`` only, so a resource the tenant deliberately deleted is never
   re-created by a retry.
2. **An event for a resource Templates did not create is ignored.** This is the common
   case, not the exception: the handler sees every destination deletion on the bus and
   most of them are of hand-made resources. The absence of a lineage item *is* the
   answer, so there is nothing to write and nothing to log as an error.
3. **Deduplicated by ``event_id``.** At-least-once delivery is the contract, and the
   conditional write refuses a redelivery rather than re-applying it.

"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.lineage import classify_lifecycle_event, runtime_id_from_detail
from infra.imports_repository import ImportsRepository

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

__all__ = ["handler"]


def _imports_repo() -> ImportsRepository:
    return ImportsRepository(os.environ["TEMPLATE_IMPORTS_TABLE_NAME"])


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], _context: LambdaContext) -> dict[str, Any]:
    """Apply one destination lifecycle event to lineage and to the entry aggregate.

    An EventBridge rule target, not an SQS consumer: the write is a single conditional
    update whose failure mode is a retry, and the rule carries its own retry policy and
    dead-letter queue. A queue in between would add ordering the handler does not need
    and a second at-least-once boundary to dedupe against.
    """
    detail_type = str(event.get("detail-type") or event.get("detail_type") or "")
    source = str(event.get("source") or "")
    detail = event.get("detail") or {}
    if not isinstance(detail, dict):
        detail = {}

    signal = classify_lifecycle_event(source, detail_type)
    if signal is None:
        # The rule should not have delivered this. Logged rather than raised: an
        # over-broad rule is a deployment problem, and failing the invocation would
        # dead-letter events that are simply not ours.
        logger.warning(
            "Ignored an event outside the lifecycle vocabulary",
            extra={"source": source, "detail_type": detail_type},
        )
        return {"applied": False, "reason": "unrecognised_event"}

    tenant_id = str(detail.get("tenant_id") or detail.get("tenantId") or "")
    runtime_resource_id = runtime_id_from_detail(detail, signal)
    # The EventBridge envelope id is the fallback: `detail.event_id` is stamped by the
    # shared publisher, but an event published by any other path would otherwise have
    # no dedupe key at all, and a missing key must not mean "apply every time".
    event_id = str(detail.get("event_id") or event.get("id") or "")

    logger.append_keys(
        destination=signal.destination,
        runtime_resource_id=runtime_resource_id,
        tenant_id=tenant_id,
    )

    if not tenant_id or not runtime_resource_id or not event_id:
        # Raised, not swallowed: a lifecycle event missing its tenant, its subject or
        # its identity is a publisher contract break, and silently dropping it would
        # leave a deleted resource marked live with nothing to show why.
        raise ValueError(
            f"{detail_type} from {source} is missing tenant_id, {signal.id_field} or event_id"
        )

    repo = _imports_repo()
    lineage = repo.record_lifecycle(
        tenant_id=tenant_id,
        destination=signal.destination,
        runtime_resource_id=runtime_resource_id,
        live=signal.live,
        reason=signal.reason,
        event_id=event_id,
    )
    if lineage is None:
        # Either not ours or already applied — both are no-ops by design.
        logger.info("No lineage record to update", extra={"detail_type": detail_type})
        return {"applied": False, "reason": "unknown_or_duplicate"}

    # The aggregate moved with it: `record_lifecycle` carries liveness to both
    # projections, because there are two callers now (this consumer and the rollback
    # machine) and two callers remembering is one caller away from a lineage item that
    # says removed beside a badge that says imported.
    logger.info(
        "Recorded resource liveness",
        extra={"live": signal.live, "reason": signal.reason, "entry_id": lineage.entry_id},
    )
    return {
        "applied": True,
        "live": signal.live,
        "entry_id": lineage.entry_id,
        "plane": lineage.plane,
    }
