"""Partial-batch reporting that keeps SQS FIFO message-group order.

An SQS FIFO batch can hold several records of one message group, in order. If a
handler fails record 3 and then succeeds record 4 of the same group, Lambda
deletes record 4 and redelivers record 3 later: the group is applied out of
order. The Lambda SQS FIFO rule is therefore to stop at the first failure in a
group and report that record **and every later record of the group** as failed.

:class:`FifoGroupGate` is that rule for handlers that build
``batchItemFailures`` by hand (Powertools' ``SqsFifoPartialProcessor`` with
``skip_group_on_error=True`` is the same rule for ``BatchProcessor`` users).
Other groups in the batch keep going, so one failing aggregate does not block the
rest. A record with no ``MessageGroupId`` (a standard queue) is never blocked, so
the gate is a no-op there and a handler can use it on either queue type.

Usage::

    gate = FifoGroupGate()
    for record in records:
        if gate.blocked(record):
            failures.append({"itemIdentifier": record["messageId"]})
            continue
        try:
            process(record)
        except Exception:
            gate.fail(record)
            failures.append({"itemIdentifier": record["messageId"]})
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

__all__ = ["FifoGroupGate", "message_group_id"]


def message_group_id(record: Mapping[str, Any]) -> str | None:
    """The record's SQS ``MessageGroupId``, or ``None`` on a standard queue."""
    attributes = record.get("attributes") or {}
    group = attributes.get("MessageGroupId")
    return str(group) if group else None


class FifoGroupGate:
    """Tracks which message groups in one batch have already failed."""

    def __init__(self) -> None:
        self._failed: set[str] = set()

    def blocked(self, record: Mapping[str, Any]) -> bool:
        """Whether an earlier record of this record's group failed in this batch."""
        group = message_group_id(record)
        return group is not None and group in self._failed

    def fail(self, record: Mapping[str, Any]) -> None:
        """Mark this record's group failed, so every later record of it is skipped."""
        group = message_group_id(record)
        if group is not None:
            self._failed.add(group)

    @property
    def failed_groups(self) -> frozenset[str]:
        """Groups that failed in this batch (for logging and metrics)."""
        return frozenset(self._failed)
