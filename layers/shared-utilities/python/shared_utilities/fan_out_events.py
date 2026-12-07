"""Fan-out item events — the contract between the node and the trigger worker.

Pure, stdlib only. It lives in ``shared_utilities`` because both sides ship that
layer: the ``fan-out-events`` node publishes with these constants, and the trigger
worker (``backend/src/pipelines/workers/trigger``) reads them, so they cannot drift.

The ``fan-out-events`` node announces each item of a collection as its own EventBridge
event, so independent pipelines can each process an item with their own retry and
failure domain. A consuming
pipeline subscribes with a ``service-event-trigger`` on :data:`FANOUT_SOURCE` /
:data:`FANOUT_DETAIL_TYPE`, narrowed to one ``topic`` by its ``detail_filter``.

The source is DEDICATED. ``media-lake.nodes`` is also where async-job completions
resume parked steps (``NodeExternalJobCompleted``), and these events carry a detail an
author shapes; keeping them apart means no template can ever look like a completion.

Because the detail is author-shaped, the trigger worker treats it as untrusted for
anything beyond data: :func:`sanitize_fan_out_detail` removes every start directive
the worker otherwise honours on a detail (a frozen state-machine ARN, a run group, a
pre-minted name, a pre-built envelope). The run is then named by
:func:`fan_out_execution_name`, deterministic per (consuming pipeline, item), so a
fan-out step that is retried and publishes the same items again starts nothing twice:
Step Functions refuses the duplicate name.
"""

from __future__ import annotations

import hashlib
from typing import Any

__all__ = [
    "FANOUT_DETAIL_TYPE",
    "FANOUT_SOURCE",
    "RESERVED_DETAIL_KEYS",
    "fan_out_execution_name",
    "fan_out_params",
    "is_fan_out_event",
    "sanitize_fan_out_detail",
]

FANOUT_SOURCE = "media-lake.fanout"
FANOUT_DETAIL_TYPE = "FanOutItem"

#: Detail keys the trigger worker reads as start directives or as the envelope. None
#: may come from an author-shaped detail.
RESERVED_DETAIL_KEYS: frozenset[str] = frozenset(
    {
        "envelope",
        "execution_name",
        "state_machine_arn_override",
        "run_group_id",
        "test_input_source",
        "re_driven_from",
        "triggered_by",
        "initiator_user_id",
        "suppress_triggers",
        "suppressTriggers",
    }
)


def is_fan_out_event(event_payload: dict[str, Any]) -> bool:
    return (
        event_payload.get("source") == FANOUT_SOURCE
        and event_payload.get("detail-type") == FANOUT_DETAIL_TYPE
    )


def sanitize_fan_out_detail(detail: dict[str, Any]) -> dict[str, Any]:
    """``detail`` without any key the worker would honour as a start directive."""
    return {k: v for k, v in detail.items() if k not in RESERVED_DETAIL_KEYS}


def fan_out_params(detail: dict[str, Any]) -> dict[str, Any]:
    """The run's ``params``: the item, and where it came from.

    A domain event's params are empty (it announces a fact). A fan-out event exists to
    hand an item to a run, so the item is the parameter set:
    ``{{nodes.<trigger>.output.params.item.*}}``.
    """
    item = detail.get("item")
    return {
        "item": item if isinstance(item, dict) else {},
        "fan_out": {
            key: detail.get(key)
            for key in (
                "topic",
                "fan_out_group_id",
                "fan_out_item_id",
                "fan_out_index",
                "fan_out_total",
                "execution_id",
                "pipeline_id",
            )
            if detail.get(key) is not None
        },
    }


def fan_out_execution_name(pipeline_id: str, item_id: str) -> str:
    """``{pipelineId}-fo-{hash16}``: one run per (consuming pipeline, item), ever."""
    digest = hashlib.sha256(f"{pipeline_id}:{item_id}".encode()).hexdigest()[:16]
    return f"{pipeline_id}-fo-{digest}"
