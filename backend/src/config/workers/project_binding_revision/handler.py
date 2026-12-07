"""Project an activated binding revision into Config's own store.

Config keeps its own copy of the binding projection because it answers two questions the query
path never asks:

* ``GET /config/settings/search/fields`` — which fields an author MAY bind. Sourced from the
  activated bindings intersected with Schema's declarations, so a field that is mapped but not
  bound is correctly shown as unbindable.
* the publish gate's **capability ceiling** — the half that stops a profile binding a field
  Schema never marked searchable.

Reading Search's copy for those would put Search on the authoring path, which is the coupling
the projected-read-model design exists to remove — the mirror image of Search never reading
Config's profiles on a query.

**Until this worker existed the only writer was the seed custom resource.** So a field bound
after deploy appeared in neither the picker nor the gate: an author could not reach it, and had
they typed the id by hand the gate would have had no capability entry to check it against. The
`ProjectionRevisionActivated` detail-type was already in the shared registry and four modules
documented this bridge; nothing emitted it and nothing consumed it.

**A revision is immutable and self-contained**, so the event carries the WHOLE binding set and
this worker writes the row whole. Replays are therefore harmless and a consumer that missed an
earlier revision still lands in the correct state — which a delta could not promise.

"""

from __future__ import annotations

import json
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.batch.types import PartialItemFailureResponse
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.search_binding import BindingProjection, FieldBinding, Operation
from infra import search_profile_repository as profile_store

from shared_utilities import EventTypes, background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

processor = BatchProcessor(event_type=EventType.SQS)


def _binding_from_wire(raw: dict[str, Any], projection: str, revision: int) -> FieldBinding | None:
    """Rebuild one binding, or None when it names no field.

    Unknown operations are DROPPED rather than failing the projection: a newer publisher may
    name an operation this deployment does not have, and refusing the whole revision for it
    would freeze the authoring surface over a field nobody asked for. An unknown operation is
    also the safe thing to drop — an absent operation means no clause, never a wrong one.
    """
    field_id = raw.get("field_id")
    if not field_id:
        return None
    valid = {o.value for o in Operation}
    operations = {
        Operation(op): path
        for op, path in (raw.get("operations") or {}).items()
        if op in valid and isinstance(path, str)
    }
    return FieldBinding(
        field_id=str(field_id),
        projection=projection,
        projection_revision=revision,
        mapping_type=str(raw.get("mapping_type") or "keyword"),
        operation_fields=operations,
        source_path=raw.get("source_path"),
        normalizer=raw.get("normalizer"),
        logical_name=raw.get("logical_name"),
        sort_mapping_type=raw.get("sort_mapping_type"),
    )


def process_event(detail_type: str, detail: dict[str, Any]) -> None:
    """Write Config's copy of one activated binding revision."""
    if detail_type != EventTypes.PROJECTION_REVISION_ACTIVATED:
        logger.debug("Ignoring %s", detail_type)
        return

    tenant_id = detail.get("tenant_id") or ""
    projection = detail.get("projection") or ""
    revision = int(detail.get("revision") or 0)
    raw_bindings = detail.get("bindings") or []

    # Every one of these is required to address the row. A default for any would write a
    # revision nothing reads, which is indistinguishable from not writing one.
    if not (tenant_id and projection and revision):
        logger.error(
            "ProjectionRevisionActivated missing addressing fields; nothing written",
            extra={"tenant_id": tenant_id, "projection": projection, "revision": revision},
        )
        return

    bindings: dict[str, FieldBinding] = {}
    for raw in raw_bindings:
        binding = _binding_from_wire(raw, projection, revision)
        if binding is not None:
            bindings[binding.field_id] = binding

    if not bindings:
        # An empty set would make every field read as unbound — the picker empties and the
        # gate loses its ceiling. Refused rather than written, because "no bindings" is
        # indistinguishable from a truncated payload and the previous revision is the safer
        # thing to keep serving.
        logger.error(
            "ProjectionRevisionActivated for %s revision %s carried no usable bindings; "
            "keeping the previous revision",
            projection,
            revision,
        )
        return

    profile_store.put_binding_projection(
        tenant_id,
        BindingProjection(
            projection=projection,
            revision=revision,
            manifest_hash=str(detail.get("manifest_hash") or ""),
            bindings=bindings,
        ),
    )
    logger.info(
        "Projected binding revision into Config",
        extra={
            "projection": projection,
            "revision": revision,
            "binding_count": len(bindings),
        },
    )


def record_handler(record: SQSRecord) -> None:
    """Handle one SQS-wrapped EventBridge message."""
    body = json.loads(record.body)
    process_event(body.get("detail-type", ""), body.get("detail") or {})


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Project activated binding revisions into Config's authoring store."""
    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
