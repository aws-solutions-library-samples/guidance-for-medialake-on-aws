"""Replay and discard, orchestrated over the failed-message store.

The interesting property of this module is how little it knows. Replay sends a
stored payload to the URL recorded on the item — captured at escalation time from
the dead-letter queue's ``medialake:replay-target`` tag — so there is no per-domain
replay code anywhere in the platform. The connector inbox this replaces looked up
its target by reading ``sqs_queue_url`` off the connector row, which is why it only
ever worked for connectors.

The ordering of each action matters more than the individual steps:

1. **Claim the item first.** Transition to ``replaying`` *before* sending, under a
   conditional write. If two operators (or an operator and a bulk action) act on the
   same item, exactly one claim succeeds and the other reports "skipped" rather than
   the payload being delivered twice.
2. **Send.**
3. **On send failure, release the claim.** Back to ``pending``, so the item stays
   actionable. Leaving it in ``replaying`` would strand it in a state no operator
   action can leave, and that is a permanent loss dressed up as a transient one.
4. **On success, resolve.** The item is closed out, moves out of the pending inbox
   index, and its retry history records the replay.

Replay-with-edits is the same flow with the payload replaced. The original is never
overwritten — ``original_message`` stays as it was and the edited body is what gets
sent — so the audit trail still shows what actually failed, not what somebody
decided to send instead.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from domain.inbox import explain_discard_refusal, explain_replay_refusal

from shared_utilities import truncate
from shared_utilities.dlq_events import DlqEventState
from shared_utilities.dlq_events import event_id as stored_event_id
from shared_utilities.events import publish_event
from shared_utilities.sqs_send import PLATFORM_TENANT, send_message

logger = Logger(child=True)

__all__ = [
    "ActionOutcome",
    "DlqEventDiscarded",
    "DlqEventReplayed",
    "discard_item",
    "replay_item",
]

_REASON_MAX_CHARS = 500

_sqs_client: Any = None


def _sqs() -> Any:
    global _sqs_client
    if _sqs_client is None:
        _sqs_client = boto3.client("sqs")
    return _sqs_client


@dataclass
class DlqEventReplayed:
    """A stored payload was sent back to its source queue.

    Carries the replay id and whether the payload was edited, but not the payload
    itself — an EventBridge event is a wide fan-out surface and the body stays in
    the scope-gated store.

    ``tenant_id`` is mandatory: the audit ingest rejects any event without one,
    so an unattributed replay event would itself be dead-lettered by audit and
    escalated as a CRITICAL audit failure. A record with
    no tenant attribution is stamped :data:`PLATFORM_TENANT`, the same decision
    ``DlqEventEscalated`` already records.
    """

    event_id: str
    tenant_id: str
    domain: str
    queue_name: str
    error_code: str
    replay_id: str
    modified: bool
    source: str = "media-lake.platform"
    detail_type: str = "DlqEventReplayed"


@dataclass
class DlqEventDiscarded:
    """An operator closed out a failure without recovering it.

    The reason is mandatory and recorded, because this is the action that destroys
    the last remaining record that the work existed.
    """

    event_id: str
    tenant_id: str
    domain: str
    queue_name: str
    error_code: str
    reason: str
    source: str = "media-lake.platform"
    detail_type: str = "DlqEventDiscarded"


class ActionOutcome:
    """The result of one replay or discard attempt.

    Attributes:
        event_id: The item acted on.
        outcome: ``replayed`` | ``discarded`` | ``skipped`` | ``failed``.
        reason: Why, for anything other than success. Always populated for
            ``skipped`` and ``failed`` — an outcome without a reason is what makes a
            bulk result summary useless.
        replay_id: Correlation id for a successful replay.
    """

    __slots__ = ("event_id", "outcome", "reason", "replay_id")

    def __init__(
        self,
        *,
        event_id: str,
        outcome: str,
        reason: str | None = None,
        replay_id: str | None = None,
    ) -> None:
        self.event_id = event_id
        self.outcome = outcome
        self.reason = reason
        self.replay_id = replay_id

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {"event_id": self.event_id, "outcome": self.outcome}
        if self.reason:
            result["reason"] = self.reason
        if self.replay_id:
            result["replay_id"] = self.replay_id
        return result


def _fifo_parameters(queue_url: str, *, group_id: str, replay_id: str) -> dict[str, str]:
    """``MessageGroupId``/``MessageDeduplicationId`` for a FIFO target, else nothing.

    SQS refuses a send to a FIFO queue without a group id. The group is the one the message was
    dead-lettered from, so the replay is ordered with the rest of its aggregate; a
    record from before groups were stored gets a group of its own. The dedup id is
    the replay id: unique per replay, so SQS never drops a deliberate replay as a
    duplicate of the original, and stable across this one send's retries.
    """
    if not queue_url.endswith(".fifo"):
        return {}
    return {"group_id": group_id or f"replay:{replay_id}", "deduplication_id": replay_id}


def _send(
    queue_url: str,
    body: str,
    *,
    replay_id: str,
    tenant_id: str,
    source: str,
    group_id: str = "",
) -> None:
    """Send a payload to a queue, re-stamping the attributes a consumer relies on.

    Routed through ``shared_utilities.sqs_send`` rather than a raw
    ``boto3`` ``send_message``: the helper is what applies this platform's queue
    conventions (the tenant stamp and the correlation id), and a second hand-rolled
    call site is a second chance to omit one. It was a raw call here, so a replayed
    message carried the tenant but not the correlation id.

    ``tenant_id`` is re-stamped because the platform convention is that every queued
    message carries it on the envelope; a replayed message that dropped it would be
    unattributable if it failed again, and would land in the platform partition
    where the tenant who owns the work cannot see it. An empty tenant becomes
    :data:`PLATFORM_TENANT`, which records the decision rather than hiding it.

    ``replay_id`` and ``replay_source`` let a downstream consumer recognise a replay
    — useful when a replay storm needs distinguishing from organic traffic.
    """
    send_message(
        queue_url,
        body,
        tenant_id=tenant_id or PLATFORM_TENANT,
        attributes={"replay_id": replay_id, "replay_source": source},
        **_fifo_parameters(queue_url, group_id=group_id, replay_id=replay_id),
        # The module's own lazily-created client is passed through rather than
        # letting the helper build its own, so the existing test seam
        # (monkeypatching ``_sqs_client``) keeps working and the client stays
        # lazy for cold starts.
        client=_sqs(),
    )


def replay_item(
    repository: Any,
    item: dict[str, Any],
    *,
    actor: str,
    modified_body: Any = None,
) -> ActionOutcome:
    """Claim, send, then resolve — or release the claim and report the failure.

    Args:
        repository: The failed-message store.
        item: The stored item, as read.
        actor: User id recorded on every transition.
        modified_body: Replacement payload for replay-with-edits. The stored
            original is left untouched.

    Returns:
        An :class:`ActionOutcome`. Never raises for an ineligible or contended item
        — both are ordinary results a bulk action needs to report per item, and a
        single caller turns them into an HTTP status.
    """
    event_id = stored_event_id(item.get("PK", ""), item.get("SK", ""))

    refusal = explain_replay_refusal(item)
    if refusal:
        return ActionOutcome(event_id=event_id, outcome="skipped", reason=refusal)

    # Claim before sending. A lost race here means somebody else is already acting
    # on this item, which is a skip, not an error.
    claimed = repository.transition(
        pk=item["PK"],
        sk=item["SK"],
        target=DlqEventState.REPLAYING.value,
        actor=actor,
    )
    if claimed is None:
        return ActionOutcome(
            event_id=event_id,
            outcome="skipped",
            reason="Another action claimed this message first.",
        )

    replay_id = str(uuid.uuid4())
    body = (
        json.dumps(modified_body, default=str)
        if modified_body is not None and not isinstance(modified_body, str)
        else (modified_body if modified_body is not None else item.get("original_message") or "")
    )

    try:
        _send(
            str(item.get("replay_target_url") or ""),
            body,
            replay_id=replay_id,
            tenant_id=str(item.get("tenant_id") or ""),
            source="modify-replay" if modified_body is not None else "replay",
            group_id=str(item.get("message_group_id") or ""),
        )
    except Exception as exc:  # noqa: BLE001 - release the claim, then report
        # Back to pending so the item stays actionable. Leaving it in ``replaying``
        # would strand it where no operator action can reach it.
        repository.transition(
            pk=item["PK"],
            sk=item["SK"],
            target=DlqEventState.PENDING.value,
            actor=actor,
        )
        logger.warning(
            "Replay send failed; released the claim",
            extra={"event_id": event_id, "error": str(exc)},
        )
        return ActionOutcome(
            event_id=event_id,
            outcome="failed",
            reason=f"Could not send to the source queue: {type(exc).__name__}",
        )

    repository.transition(
        pk=item["PK"],
        sk=item["SK"],
        target=DlqEventState.RESOLVED.value,
        actor=actor,
    )

    publish_event(
        DlqEventReplayed(
            event_id=event_id,
            tenant_id=str(item.get("tenant_id") or "") or PLATFORM_TENANT,
            domain=str(item.get("domain") or ""),
            queue_name=str(item.get("queue_name") or ""),
            error_code=str(item.get("error_code") or ""),
            replay_id=replay_id,
            modified=modified_body is not None,
        )
    )
    return ActionOutcome(event_id=event_id, outcome="replayed", replay_id=replay_id)


def discard_item(
    repository: Any,
    item: dict[str, Any],
    *,
    actor: str,
    reason: str,
) -> ActionOutcome:
    """Close out a failure without recovering it.

    The reason is required by the caller and recorded on the item as well as in the
    audit event. This is the action that destroys the last remaining record that a
    unit of work existed, so "who decided, and why" has to survive it.
    """
    event_id = stored_event_id(item.get("PK", ""), item.get("SK", ""))

    refusal = explain_discard_refusal(item)
    if refusal:
        return ActionOutcome(event_id=event_id, outcome="skipped", reason=refusal)

    updated = repository.transition(
        pk=item["PK"],
        sk=item["SK"],
        target=DlqEventState.DISCARDED.value,
        actor=actor,
        reason=truncate(reason, _REASON_MAX_CHARS),
    )
    if updated is None:
        return ActionOutcome(
            event_id=event_id,
            outcome="skipped",
            reason="Another action claimed this message first.",
        )

    publish_event(
        DlqEventDiscarded(
            event_id=event_id,
            tenant_id=str(item.get("tenant_id") or "") or PLATFORM_TENANT,
            domain=str(item.get("domain") or ""),
            queue_name=str(item.get("queue_name") or ""),
            error_code=str(item.get("error_code") or ""),
            reason=truncate(reason, _REASON_MAX_CHARS),
        )
    )
    return ActionOutcome(event_id=event_id, outcome="discarded")
