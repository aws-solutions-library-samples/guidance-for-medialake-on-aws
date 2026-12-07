"""Pipelines → realtime channel mapping (owned by the pipelines domain).

The generalized WebSocket transport is domain-agnostic: producers emit a
``RealtimePublishRequested`` envelope (via ``shared_utilities.publish_realtime``)
carrying tenant-scoped channels + an already-lens-shaped payload, and the shared
fan-out delivers it as-is. This module is the pipelines half of that contract —
it maps a pipelines execution EventBridge event to the set of channels it fans
out to and the payload each channel is allowed to see.

Previously this mapping (and a bespoke fan-out Lambda) lived inside the
notifications ``realtime`` package. It now lives here, in the domain that owns
the events, so the transport carries no per-domain code.

**Least privilege per channel.** ``asset``-scope channels may only carry the
asset-lens field set — never the full node graph. ``execution`` / ``pipeline`` /
``tenant`` / ``rungroup`` channels are full-lens (subscription is already
pipeline-read-gated). Because the transport delivers the envelope payload as-is,
this module must shape the payload per channel BEFORE publishing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Fields an asset-lens realtime payload may carry (mirrors the REST asset lens).
_ASSET_LENS_FIELDS = frozenset(
    {
        "type",
        "execution_id",
        "pipeline_id",
        "pipeline_name",
        "status",
        "current_node",
        "progress",
        "start_time",
        "end_time",
        "duration_seconds",
    }
)

_MESSAGE_TYPE = {
    "ExecutionStarted": "execution.status",
    "ExecutionCompleted": "execution.status",
    "ExecutionFailed": "execution.status",
    "NodeRunStarted": "execution.step",
    "NodeRunSucceeded": "execution.step",
    "NodeRunFailed": "execution.step",
    "NodeRunCompleted": "execution.step",
    "Execution.StepCompleted": "execution.step",
}


@dataclass(frozen=True)
class ChannelMessage:
    """One channel-addressed, already-lens-shaped realtime message."""

    tenant: str
    channel: str
    type: str
    payload: dict[str, Any] = field(default_factory=dict)


def _channel_scope(channel: str) -> str:
    parts = channel.split(":", 2)
    return parts[1] if len(parts) == 3 else "asset"


def shape_payload_for_channel(channel: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Scope a payload to what the channel's lens permits (least privilege)."""
    scope = _channel_scope(channel)
    # ``correlation`` (news-persona decomposition, E-5): one story's runs — full-lens
    # like ``pipeline``; the subscription carries pipeline view.
    if scope in ("execution", "pipeline", "tenant", "rungroup", "correlation"):
        return payload
    return {k: v for k, v in payload.items() if k in _ASSET_LENS_FIELDS}


def channels_for_execution(
    execution_id: str, pipeline_id: str, involved_assets: list[str]
) -> list[str]:
    """Full-lens channels for the execution + pipeline, plus one per asset."""
    channels = [
        f"executions:execution:{execution_id}",
        f"executions:pipeline:{pipeline_id}",
    ]
    channels.extend(f"executions:asset:{a}" for a in involved_assets)
    return channels


def map_execution_event(detail_type: str, detail: dict[str, Any]) -> list[ChannelMessage]:
    """Map a pipelines execution event → per-channel lens-shaped messages.

    Returns [] for events that carry no realtime-relevant update or lack
    identity. Accepts both camelCase (older producers) and snake_case detail.
    """
    tenant_id = detail.get("tenantId") or detail.get("tenant_id")
    execution_id = (
        detail.get("executionId") or detail.get("execution_id") or detail.get("pipelineRunId")
    )
    pipeline_id = detail.get("pipelineId") or detail.get("pipeline_id")
    if not (tenant_id and execution_id and pipeline_id):
        return []

    msg_type = _MESSAGE_TYPE.get(detail_type)
    if msg_type is None:
        return []

    involved = list(detail.get("involvedAssets") or detail.get("involved_assets") or [])
    run_group_id = detail.get("runGroupId") or detail.get("run_group_id")
    correlation_id = detail.get("correlationId") or detail.get("correlation_id")

    payload = {
        "type": msg_type,
        "execution_id": execution_id,
        "pipeline_id": pipeline_id,
        "pipeline_name": detail.get("pipelineName") or detail.get("pipeline_name"),
        "status": detail.get("status"),
        "current_node": detail.get("stepName") or detail.get("currentNode"),
        "progress": detail.get("progress"),
        **({"run_group_id": run_group_id} if run_group_id else {}),
        # The story this run belongs to. The frame does NOT carry a snapshot
        # revision: the publisher sees one event, not the set, so the client
        # refetches the graph and compares the REST ``snapshot_revision`` itself.
        **({"correlation_id": correlation_id} if correlation_id else {}),
    }

    channels = channels_for_execution(execution_id, pipeline_id, involved)
    # Tenant-wide hub channel (full-lens): the Executions Hub subscribes here.
    channels.append(f"executions:tenant:{tenant_id}")
    # Run-group channel: Asset Bin live per-status counts.
    if run_group_id:
        channels.append(f"executions:rungroup:{run_group_id}")
    if correlation_id:
        # Correlation view: every run in one story fans in here, so the view
        # refreshes when any of them moves without subscribing per execution.
        channels.append(f"executions:correlation:{correlation_id}")

    return [
        ChannelMessage(tenant_id, ch, msg_type, shape_payload_for_channel(ch, payload))
        for ch in channels
    ]
