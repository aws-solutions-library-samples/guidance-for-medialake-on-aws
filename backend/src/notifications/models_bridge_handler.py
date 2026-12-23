"""Models → Notification bridge.

Translates ``media-lake.models`` ``AliasFitChanged`` events into one notification per
owner. The Models catalog sync publishes the event when a model an alias routes to
changed (removed, deprecated, a different shape) and a prompt or a pipeline node that
follows the alias became ``cannot run``. The event names the owners to tell — the
alias's creator and each affected prompt's owner — so no cross-domain table read
happens here.

Accepts direct EventBridge invocations and SQS-batched envelopes, like the other
bridges.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from shared_utilities.api_helpers import to_snake_case_dict

from bridge_common import (
    BridgePublishError,
    SourceEvent,
    publish_notification_request,
    require_bus_name,
    run_batch,
)
from models import NotificationPriority, NotificationType

logger = Logger()
tracer = Tracer()
metrics = Metrics()

#: The alias editor, where the owner re-points the alias.
UI_BASE_PATH = "/platform/models/aliases"


def _action_url(alias_id: str) -> str:
    return f"{UI_BASE_PATH}/{alias_id}"


def _body(detail: dict[str, Any]) -> str:
    alias = detail.get("alias_display_name") or detail.get("alias_id") or "an alias"
    changed = ", ".join(detail.get("changed_models") or []) or "a model it routes to"
    failing = detail.get("cannot_run") or []
    prompts = sorted({str(f.get("prompt_id")) for f in failing if f.get("kind") == "prompt"})
    nodes = [f for f in failing if f.get("kind") == "binding"]
    parts = [f"The catalog changed {changed}, and {alias!r} now cannot run"]
    if prompts:
        parts.append(f"{len(prompts)} prompt{'s' if len(prompts) != 1 else ''} that recommend it")
    if nodes:
        pipelines = sorted({str(n.get("pipeline_name") or n.get("pipeline_id")) for n in nodes})
        parts.append(
            f"{len(nodes)} pipeline node{'s' if len(nodes) != 1 else ''} in "
            + ", ".join(pipelines[:3])
            + (" and more" if len(pipelines) > 3 else "")
        )
    first_reason = str((failing[0] or {}).get("reason") or "") if failing else ""
    text = parts[0] + (" " + " and ".join(parts[1:]) if len(parts) > 1 else "") + "."
    if first_reason:
        text += f" First reason: {first_reason}"
    return text + " Re-point the alias or update the prompt."


def _process_record(*, source: SourceEvent, bus_name: str) -> int:
    detail = to_snake_case_dict(source.detail)
    tenant_id = str(detail.get("tenant_id") or "")
    alias_id = str(detail.get("alias_id") or "")
    owners = [str(o) for o in (detail.get("owner_user_ids") or []) if o]
    if source.detail_type != "AliasFitChanged" or not tenant_id or not alias_id:
        logger.warning(
            "Models event missing tenant or alias, or not AliasFitChanged; skipping",
            extra={"detail_type": source.detail_type, "alias_id": alias_id},
        )
        return 0
    if not owners:
        logger.info("AliasFitChanged names no owner to tell", extra={"alias_id": alias_id})
        return 0

    published = 0
    for owner in dict.fromkeys(owners):
        ok = publish_notification_request(
            bus_name=bus_name,
            source=source,
            tenant_id=tenant_id,
            recipient_user_id=owner,
            notification_type=NotificationType.JOB_FAILED,
            priority=NotificationPriority.HIGH,
            title=f"{detail.get('alias_display_name') or alias_id} can no longer run some prompts",
            body=_body(detail),
            action_url=_action_url(alias_id),
            group_key=f"alias-fit:{alias_id}",
            metadata={
                "kind": "alias_fit",
                "alias_id": alias_id,
                "changed_models": list(detail.get("changed_models") or []),
                "cannot_run_count": len(detail.get("cannot_run") or []),
                "checked_at": str(detail.get("checked_at") or ""),
            },
            correlation_id=detail.get("correlation_id"),
            metrics=metrics,
        )
        if not ok:
            metrics.add_metric(name="BridgePublishErrors", unit=MetricUnit.Count, value=1)
            raise BridgePublishError("NotificationRequested publish was not accepted")
        published += 1
    metrics.add_metric(name="AliasFitEventsBridged", unit=MetricUnit.Count, value=1)
    return published


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Bridge ``AliasFitChanged`` to one notification per owner."""
    bus_name = require_bus_name(os.environ.get("EVENT_BUS_NAME", ""))
    return run_batch(event, bus_name=bus_name, process=_process_record, metrics=metrics)
