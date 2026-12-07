"""Job groups: one parked step waiting for N member jobs (pure logic + DynamoDB updates).

``invoke-pipeline`` in ``wait_all`` mode starts one child pipeline per item and parks
ONE task token on all of them (``medialake_node_core.async_jobs.register_async_job_group``):
a ``GROUP#{group_id}`` record holds the token, the size and the failure policy, and each
member's pending-job record carries ``group_id`` / ``group_index`` in its metadata.

For a member's completion the router writes the member's own documents under
``{output_prefix}children/{index}/`` (never the step's ``output.json``, which every
member would overwrite), then calls :func:`record_member`, which counts the member on
the group record exactly once (conditional on its index not being there yet), and
decides whether this completion is the one that resumes the step:

* ``fail``     — a member failed under ``fail_fast`` and this call moved the group to
  ``failed``. The router sends the task failure with the member's error.
* ``complete`` — this was the last member and this call moved the group to
  ``completed``. The router writes the aggregated ``output.json`` and sends success.
* ``wait``     — more members to come, or the group already ended (a late member
  after a ``fail_fast`` failure, or a redelivered completion).

Both transitions are conditional on ``status = pending``, so two routers finishing the
last two members at once resume the step once.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from botocore.exceptions import ClientError

__all__ = ["GroupOutcome", "aggregate_output", "group_key", "member_of", "record_member"]


@dataclass(frozen=True)
class GroupOutcome:
    action: str  # "fail" | "complete" | "wait"
    task_token: str = ""
    group: dict[str, Any] = field(default_factory=dict)


def member_of(metadata: dict[str, Any]) -> tuple[str, int] | None:
    """``(group_id, index)`` when the pending job belongs to a group, else ``None``."""
    group_id = metadata.get("group_id")
    index = metadata.get("group_index")
    if not group_id or index is None:
        return None
    try:
        return str(group_id), int(index)
    except (TypeError, ValueError):
        return None


def group_key(tenant_id: str, group_id: str) -> dict[str, str]:
    return {"PK": f"TENANT#{tenant_id}", "SK": f"GROUP#{group_id}"}


def record_member(
    table: Any,
    *,
    tenant_id: str,
    group_id: str,
    index: int,
    member: dict[str, Any],
    succeeded: bool,
) -> GroupOutcome:
    """Count one member on its group; return what this completion must do."""
    key = group_key(tenant_id, group_id)
    try:
        response = table.update_item(
            Key=key,
            UpdateExpression="SET members.#i = :m ADD done_count :one, failed_count :f",
            ConditionExpression="attribute_exists(PK) AND attribute_not_exists(members.#i)",
            ExpressionAttributeNames={"#i": str(index)},
            ExpressionAttributeValues={
                ":m": member,
                ":one": 1,
                ":f": 0 if succeeded else 1,
            },
            ReturnValues="ALL_NEW",
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            # Already counted (redelivery) or the group has expired: nothing to do.
            return GroupOutcome("wait")
        raise
    group = response["Attributes"]
    if group.get("status") != "pending":
        return GroupOutcome("wait")
    if not succeeded and group.get("failure_policy", "fail_fast") == "fail_fast":
        if _transition(table, key, "failed"):
            return GroupOutcome("fail", str(group["task_token"]), group)
        return GroupOutcome("wait")
    last = int(group.get("done_count", 0)) >= int(group.get("size", 0))
    if last and _transition(table, key, "completed"):
        return GroupOutcome("complete", str(group["task_token"]), group)
    return GroupOutcome("wait")


def _transition(table: Any, key: dict[str, str], status: str) -> bool:
    try:
        table.update_item(
            Key=key,
            UpdateExpression="SET #s = :to",
            ConditionExpression="#s = :pending",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":to": status, ":pending": "pending"},
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise
    return True


def aggregate_output(group: dict[str, Any]) -> dict[str, Any]:
    """The step's output once every member finished: one entry per child, in order."""
    members = group.get("members") or {}
    children = [
        {"index": int(i), **{k: v for k, v in dict(members[i]).items() if v not in (None, "")}}
        for i in sorted(members, key=int)
    ]
    failed = [c for c in children if c.get("status") != "completed"]
    return {
        "children": children,
        "count": len(children),
        "succeeded": len(children) - len(failed),
        "failed": len(failed),
        "status": "completed" if not failed else "completed_with_failures",
        "group_id": str(group.get("group_id") or ""),
    }
