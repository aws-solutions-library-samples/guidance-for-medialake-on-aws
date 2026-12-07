"""Execution → Notification bridge (initiator-scoped).

This Lambda translates pipeline EXECUTION lifecycle events
(``media-lake.pipelines`` source, ``ExecutionCompleted`` /
``ExecutionFailed``) into a bell notification for the **user who launched the
run**: a user asks the interface agent to run a workflow on an asset, and when it finishes they get a
bell notification (and toast on failure) because they kicked it off.

Distinct from ``pipeline_bridge_handler`` (pipeline authoring lifecycle —
Created/Deployed/DeploymentFailed, fanned out to subscribers) and from the
execution *realtime* consumer (which drives the live executions UI over
WebSocket). This bridge drives the **bell** for the single initiator.

Routing rule:
* Notify ``detail.initiator_user_id`` — and only that user — when present.
  Event/system-triggered runs carry no initiator and are ignored here (no
  inbox to notify; the realtime consumer still updates the live UI).

A transient delivery failure fails the source record so the queue retries it.

This Lambda also bridges Agent Fabric ``AgentInterruptOpened`` events
(``media-lake.agents`` source) into approver notifications. A run that paused on a *task* or *external*
root run (children included) notifies its approvers with a link to the
interrupt page; a chat-rooted interrupt notifies nobody (it shows in the chat
only). The policy is the pure ``agent_interrupt_decision`` module; the
best-effort team-member expansion (a failed team lookup drops that team,
logs a metric and never aborts the batch) lives here.

"""

from __future__ import annotations

import dataclasses
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from shared_utilities.api_helpers import to_snake_case_dict
from shared_utilities.directory import list_team_member_ids

from agent_interrupt_decision import build_interrupt_plan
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

# The user-facing executions view (TanStack route). The bell deep-links here;
# the specific execution is passed as a query param the page can select on.
UI_EXECUTIONS_PATH = "/workflows/executions"

# Base URL for the Media Lake UI. The interrupt bell deep-links to
# ``{UI_BASE_URL}/interrupts/{interruptId}``. Empty in environments
# that have not wired it, in which case the link is a root-relative path.
UI_BASE_URL = os.environ.get("UI_BASE_URL", "")

# Injection seam for the best-effort team-member lookup; patched in
# tests. The directory helper already degrades failures to an empty list, but
# the handler wraps each call so a hard failure drops that team with a metric.
_list_team_member_ids = list_team_member_ids

# Source principal for the signed teams-member read.
_TEAMS_SOURCE_SERVICE = "NotificationsService"

# Lazy singletons
_events_client: Any = None


def _get_events_client() -> Any:
    global _events_client
    if _events_client is None:
        _events_client = boto3.client("events")
    return _events_client


# ---------------------------------------------------------------------------
# Templating
# ---------------------------------------------------------------------------


_PIPELINE_NAME_FALLBACK = "workflow"


def _label(detail: dict[str, Any]) -> str:
    """Human-friendly label for the workflow (name, falling back to id)."""
    return detail.get("pipeline_name") or detail.get("pipeline_id") or _PIPELINE_NAME_FALLBACK


def _build_template(
    detail_type: str, detail: dict[str, Any]
) -> tuple[NotificationType, NotificationPriority, str, str] | None:
    """Return ``(type, priority, title, body)`` for the initiator, or ``None``."""
    label = _label(detail)

    if detail_type == "ExecutionCompleted":
        return (
            NotificationType.JOB_COMPLETED,
            NotificationPriority.NORMAL,
            "Workflow finished",
            f"The workflow {label!r} you launched finished successfully.",
        )

    if detail_type == "ExecutionFailed":
        message = detail.get("error_message") or "see the execution for details"
        return (
            NotificationType.JOB_FAILED,
            NotificationPriority.HIGH,
            "Workflow failed",
            f"The workflow {label!r} you launched failed: {message}",
        )

    return None


def _action_url(detail: dict[str, Any]) -> str:
    """Deep-link to the executions view, focused on this execution when known."""
    execution_id = detail.get("execution_id")
    if execution_id:
        return f"{UI_EXECUTIONS_PATH}?executionId={execution_id}"
    return UI_EXECUTIONS_PATH


# ---------------------------------------------------------------------------
# EventBridge publish
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Per-record processing
# ---------------------------------------------------------------------------


def _process_record(*, source: SourceEvent, bus_name: str) -> dict[str, int]:
    """Fan a single terminal execution event to its initiator (if any)."""
    detail_type = source.detail_type
    if detail_type == "AgentInterruptOpened":
        return _process_interrupt_record(source=source, bus_name=bus_name)
    detail = to_snake_case_dict(source.detail)
    tenant_id = detail.get("tenant_id") or ""
    pipeline_id = detail.get("pipeline_id") or ""
    execution_id = detail.get("execution_id") or ""
    initiator_user_id = detail.get("initiator_user_id") or ""
    correlation_id = detail.get("correlation_id")

    if not tenant_id or not initiator_user_id:
        # No initiator → nobody kicked it off through the agent/manual path;
        # the realtime consumer still updates the live UI. Nothing to notify.
        logger.debug(
            "Execution event has no initiator; skipping bell notification",
            extra={
                "detail_type": detail_type,
                "pipeline_id": pipeline_id,
                "execution_id": execution_id,
                "has_tenant": bool(tenant_id),
            },
        )
        return {"recipients": 0, "published": 0}

    template = _build_template(detail_type, detail)
    if template is None:
        logger.warning("Unhandled execution event detail-type", extra={"detail_type": detail_type})
        return {"recipients": 0, "published": 0}

    notification_type, priority, title, body = template
    metadata = {
        "pipeline_id": pipeline_id,
        "pipeline_name": detail.get("pipeline_name") or "",
        "execution_id": execution_id,
    }
    if detail_type == "ExecutionFailed":
        metadata["error_type"] = detail.get("error_type") or ""

    published = 0
    if publish_notification_request(
        bus_name=bus_name,
        source=source,
        tenant_id=tenant_id,
        recipient_user_id=initiator_user_id,
        notification_type=notification_type,
        priority=priority,
        title=title,
        body=body,
        action_url=_action_url(detail),
        metadata=metadata,
        correlation_id=correlation_id,
        metrics=metrics,
    ):
        published = 1
    else:
        metrics.add_metric(name="BridgePublishErrors", unit=MetricUnit.Count, value=1)
        raise BridgePublishError("NotificationRequested publish was not accepted")

    metrics.add_metric(name="AgentExecutionEventsBridged", unit=MetricUnit.Count, value=1)
    metrics.add_metric(
        name="NotificationsPublishedFromAgentExecutionBridge",
        unit=MetricUnit.Count,
        value=published,
    )
    logger.info(
        "Execution event bridged to initiator",
        extra={
            "detail_type": detail_type,
            "tenant_id": tenant_id,
            "pipeline_id": pipeline_id,
            "execution_id": execution_id,
            "recipient_user_id": initiator_user_id,
            "published": published,
        },
    )
    return {"recipients": 1, "published": published}


# ---------------------------------------------------------------------------
# AgentInterruptOpened → approver notifications
# ---------------------------------------------------------------------------


def _resolve_approver_recipients(detail: dict[str, Any], tenant_id: str) -> list[str]:
    """Best-effort recipient list for an interrupt's approver rule.

    ``approver`` carries exactly one of ``user_id`` (the only recipient) or
    ``team_ids`` (expanded to member user ids, in team order). A team lookup
    that fails drops that team, logs with a metric, and never aborts the batch
    — the pure plan builder then de-duplicates and caps the result.
    """
    approver = detail.get("approver") or {}
    user_id = approver.get("user_id")
    if user_id:
        return [user_id]

    recipients: list[str] = []
    for team_id in approver.get("team_ids") or []:
        if not team_id:
            continue
        try:
            recipients.extend(
                _list_team_member_ids(tenant_id, team_id, source_service=_TEAMS_SOURCE_SERVICE)
            )
        except Exception:  # noqa: BLE001 — a failed lookup drops that team only
            logger.exception(
                "Failed to resolve interrupt approver team; dropping it",
                extra={"tenant_id": tenant_id, "team_id": team_id},
            )
            metrics.add_metric(
                name="AgentInterruptMemberLookupErrors", unit=MetricUnit.Count, value=1
            )
    return recipients


def _deliver_interrupt_notification(
    *,
    bus_name: str,
    source: SourceEvent,
    tenant_id: str,
    recipient_user_id: str,
    interrupt_id: str,
    action_url: str,
    metadata: dict[str, Any],
    correlation_id: str | None,
) -> bool:
    """Deliver one approver bell in process, like every other bridge.

     The ``group_key`` is stable per interrupt and recipient, so a redelivered
     event is one bell (no duplicate on relay). The link carries no token.
    A transient delivery failure raises, so ``run_batch`` fails this
     source record and the queue retries it rather than dropping the bell.
    """
    # Delivery dedupes on (tenant, source event id, recipient, type). A
    # republished AgentInterruptOpened gets a new EventBridge id, so the source
    # identity is the interrupt itself: one bell per interrupt per approver.
    keyed = dataclasses.replace(source, source_event_id=f"agent-interrupt:{interrupt_id}")
    return publish_notification_request(
        bus_name=bus_name,
        source=keyed,
        tenant_id=tenant_id,
        recipient_user_id=recipient_user_id,
        notification_type=NotificationType.APPROVAL_REQUESTED,
        priority=NotificationPriority.HIGH,
        title="Your approval is needed",
        body="An agent run paused and needs your decision.",
        action_url=action_url,
        metadata={"tenant_id": tenant_id, **metadata},
        correlation_id=correlation_id,
        group_key=f"agent-interrupt:{interrupt_id}:{recipient_user_id}",
        metrics=metrics,
    )


def _process_interrupt_record(*, source: SourceEvent, bus_name: str) -> dict[str, int]:
    """Turn one ``AgentInterruptOpened`` event into approver notifications."""
    detail = to_snake_case_dict(source.detail)
    tenant_id = detail.get("tenant_id") or ""
    interrupt_id = detail.get("interrupt_id") or ""
    run_id = detail.get("run_id") or ""
    run_kind = detail.get("run_kind") or ""

    if not tenant_id or not interrupt_id:
        logger.warning(
            "AgentInterruptOpened missing tenant_id or interrupt_id; skipping",
            extra={"has_tenant": bool(tenant_id), "interrupt_id": interrupt_id},
        )
        return {"recipients": 0, "published": 0}

    recipients = _resolve_approver_recipients(detail, tenant_id)
    plan = build_interrupt_plan(detail, resolved_recipients=recipients, ui_base_url=UI_BASE_URL)

    if not plan.should_notify:
        logger.debug(
            "Interrupt not notified",
            extra={
                "tenant_id": tenant_id,
                "interrupt_id": interrupt_id,
                "run_kind": run_kind,
                "skip_reason": plan.skip_reason,
            },
        )
        return {"recipients": 0, "published": 0}

    if plan.notify_truncated:
        metrics.add_metric(name="AgentInterruptNotifyTruncated", unit=MetricUnit.Count, value=1)

    metadata = {
        "interrupt_id": interrupt_id,
        "run_id": run_id,
        "run_kind": run_kind,
        "interrupt_kind": detail.get("kind") or "",
        "notify_truncated": plan.notify_truncated,
    }
    correlation_id = detail.get("correlation_id")

    published = 0
    for recipient in plan.recipients:
        if _deliver_interrupt_notification(
            bus_name=bus_name,
            source=source,
            tenant_id=tenant_id,
            recipient_user_id=recipient,
            interrupt_id=interrupt_id,
            action_url=plan.action_url,
            metadata=metadata,
            correlation_id=correlation_id,
        ):
            published += 1

    metrics.add_metric(name="AgentInterruptsBridged", unit=MetricUnit.Count, value=1)
    logger.info(
        "Agent interrupt bridged to approvers",
        extra={
            "tenant_id": tenant_id,
            "interrupt_id": interrupt_id,
            "run_kind": run_kind,
            "recipients": len(plan.recipients),
            "published": published,
            "notify_truncated": plan.notify_truncated,
        },
    )
    return {"recipients": len(plan.recipients), "published": published}


# ---------------------------------------------------------------------------
# Lambda entry point
# ---------------------------------------------------------------------------


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Bridge terminal execution events to initiator ``NotificationRequested`` events.

    Accepts both direct EventBridge invocations and SQS-batched envelopes.
    """
    bus_name = require_bus_name(os.environ.get("EVENT_BUS_NAME", ""))
    return run_batch(event, bus_name=bus_name, process=_process_record, metrics=metrics)
