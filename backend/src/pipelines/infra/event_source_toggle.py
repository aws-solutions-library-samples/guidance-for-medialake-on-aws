"""Toggle an SQS→Lambda event-source-mapping's Enabled state.

Pausing the ESM (Enabled=False) lets messages accumulate on the SQS queue
(the EventBridge rule keeps feeding it); re-enabling drains the backlog.
This is the buffering primitive shared by the pipeline enable/disable
endpoints and the deploy ESM-state alignment.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

_TRANSITIONAL = {"Enabling", "Disabling", "Creating", "Updating"}


class ToggleStatus(str, Enum):
    UPDATED = "updated"  # state changed
    NO_OP = "no_op"  # already in the desired state
    NOT_FOUND = "not_found"  # no ESM (e.g. pipeline with no queue trigger)
    PENDING = "pending"  # ESM mid-transition; caller should retry


@dataclass(frozen=True)
class ToggleResult:
    status: ToggleStatus
    uuid: str | None = None


def set_event_source_enabled(
    lambda_client, *, queue_arn: str, function_name: str, enabled: bool
) -> ToggleResult:
    resp = lambda_client.list_event_source_mappings(
        EventSourceArn=queue_arn, FunctionName=function_name
    )
    mappings = resp.get("EventSourceMappings", [])
    if not mappings:
        return ToggleResult(ToggleStatus.NOT_FOUND)

    m = mappings[0]
    uuid = m["UUID"]
    state = m.get("State", "")
    if state in _TRANSITIONAL:
        return ToggleResult(ToggleStatus.PENDING, uuid)

    already = (state == "Enabled") == enabled
    if already:
        return ToggleResult(ToggleStatus.NO_OP, uuid)

    lambda_client.update_event_source_mapping(UUID=uuid, Enabled=enabled)
    return ToggleResult(ToggleStatus.UPDATED, uuid)
