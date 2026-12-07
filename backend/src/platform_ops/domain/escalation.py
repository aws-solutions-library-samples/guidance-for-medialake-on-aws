"""Turning a dead-lettered SQS record into a stored failure — pure, no I/O.

A message on a dead-letter queue is a remarkably poor witness to its own failure.
SQS records *that* delivery was exhausted, never *why*: the body is the original
payload, byte for byte, with no error attached. So everything an operator needs —
what went wrong, which object it was about, which tenant owns it — has to be
recovered from whatever the producers and the failure mechanism happened to leave
behind. This module is that recovery, and it is deliberately explicit about how
much of it is a guess.

Three extractions, in descending order of confidence:

**Error code.** Best case, a worker stamped ``error_code`` into the message
attributes before the message was dead-lettered — the only source that is
actually authoritative. Next best, the record is a Lambda asynchronous failure
destination, whose envelope carries a real ``responsePayload.errorType``. For a
plain SQS redrive DLQ there is genuinely nothing, and the honest answer is
``None`` → ``UNKNOWN``, which the taxonomy treats as retryable so an unrecognised
failure is never permanently escalated on a guess.

**Dedupe key.** This decides item identity, so getting it wrong is the difference
between "one problem, seen 44 times" and "44 problems". A real business
identifier is used when one is present; a canonical JSON encoding of the body is
the fallback, which at least makes byte-identical redeliveries converge. Falling
back to the SQS message id would be the worst option available — every delivery
gets a fresh one, so every redelivery would create a new row and the attempt
count would always read 1.

**Stored payload.** The payload is the whole reason replay is possible, so it is
stored. But an SQS message can be 256 KB and a DynamoDB item is capped at 400 KB,
and this item also carries indexes, history and attributes — so a large payload
must be truncated or the write fails outright and the failure is lost a second
time, this time by us. Truncation is recorded on the item so the inbox can refuse
to offer replay on a payload it knows is incomplete, rather than replaying a
half-message.
"""

from __future__ import annotations

import json
from typing import Any

__all__ = [
    "MAX_STORED_PAYLOAD_BYTES",
    "ExtractedFailure",
    "extract_dedupe_key",
    "extract_error_code",
    "extract_failure",
    "is_own_escalation_event",
    "is_transport_failure",
    "flatten_message_attributes",
    "parse_body",
    "truncate_payload",
]

#: Ceiling on the stored payload.
#:
#: DynamoDB caps an item at 400 KB, but the usable budget for the payload is well
#: under that. The item also carries three index key pairs, the message attributes,
#: and a ``retry_history`` list that grows on every convergence — and because the
#: write is an update expression rather than a put, the payload is counted on the
#: request as well as in the resulting item. 200 KB was tried first and was rejected
#: with "Item size to update has exceeded the maximum allowed size".
#:
#: 128 KB leaves the rest of the item roughly 270 KB of headroom, which is enough
#: for a long retry history on a failure that has recurred for weeks. It still
#: admits essentially every real message whole: SQS allows 256 KB but platform event
#: payloads are single-digit KB, and the messages that approach the limit are
#: precisely the batch payloads whose replay an operator should be reviewing rather
#: than firing blind.
MAX_STORED_PAYLOAD_BYTES = 128 * 1024

#: Message-attribute names a producer may use to declare why the work failed.
#: ``ERROR_CODE`` is EventBridge's own name on a rule-target dead-letter record;
#: without it a transport failure would be stored as ``UNKNOWN`` and treated as a
#: retryable processing error.
_ERROR_CODE_KEYS = ("error_code", "errorCode", "ERROR_CODE")

#: EventBridge rule-target DLQ attributes that only a TRANSPORT failure carries
#: (EventBridge could not deliver the event to the target). Their presence is
#: what tells a transport failure apart from a processing failure when both
#: share one queue, which is the Durable Event Handoff's shape.
_TRANSPORT_ATTRIBUTE_KEYS = (
    "RULE_ARN",
    "TARGET_ARN",
    "ERROR_MESSAGE",
    "EXHAUSTED_RETRY_CONDITION",
    "RETRY_ATTEMPTS",
)

#: Attribute names carrying an explicit dedupe identity, checked before anything
#: is inferred from the payload.
_DEDUPE_KEYS = ("dedupe_key", "dedupeKey")

#: Body fields that identify the thing the message was about, most specific first.
#: A storage URI beats an id because it survives re-ingestion of the same object
#: under a new asset id — the failure is about the object, not the record.
_IDENTITY_FIELDS = (
    "storage_uri",
    "storageUri",
    "asset_id",
    "assetId",
    "entity_id",
    "entityId",
    "s3_key",
    "object_key",
    "objectKey",
    "id",
)


class ExtractedFailure:
    """What could be recovered about one dead-lettered message.

    Attributes:
        error_code: The failure code, or ``None`` when the record carries no
            evidence of one. ``None`` is meaningful and is not replaced with a
            placeholder here — the taxonomy decides what an absent code means.
        dedupe_key: Stable identity for the failed thing; drives item convergence.
        payload: The stored payload, possibly truncated.
        payload_truncated: Whether ``payload`` is incomplete, in which case replay
            must not be offered.
        message_attributes: Flattened attributes, preserved for the inbox and for
            re-stamping on replay.
        transport: Whether this is an EventBridge rule-target delivery failure
            (the event never reached the consumer) rather than a processing
            failure. Decided by the presence of EventBridge's own attributes.
        rule_arn: The failing rule, when ``transport``; otherwise ``None``.
        target_arn: The target EventBridge could not reach, when ``transport``.
    """

    __slots__ = (
        "dedupe_key",
        "error_code",
        "message_attributes",
        "payload",
        "payload_truncated",
        "rule_arn",
        "target_arn",
        "transport",
    )

    def __init__(
        self,
        *,
        error_code: str | None,
        dedupe_key: str,
        payload: str,
        payload_truncated: bool,
        message_attributes: dict[str, str],
        transport: bool = False,
        rule_arn: str | None = None,
        target_arn: str | None = None,
    ) -> None:
        self.error_code = error_code
        self.dedupe_key = dedupe_key
        self.payload = payload
        self.payload_truncated = payload_truncated
        self.message_attributes = message_attributes
        self.transport = transport
        self.rule_arn = rule_arn
        self.target_arn = target_arn

    def __repr__(self) -> str:  # pragma: no cover - diagnostic only
        return (
            f"ExtractedFailure(error_code={self.error_code!r}, "
            f"dedupe_key={self.dedupe_key!r}, truncated={self.payload_truncated})"
        )


def parse_body(raw: str | None) -> Any:
    """Decode a message body as JSON, or return ``None`` if it is not JSON.

    A dead-letter body can be anything a producer sent, including plain text and
    malformed JSON. Failing to parse is normal and must not stop escalation — an
    unparseable message is exactly the kind that most needs to be preserved.
    """
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return None


def flatten_message_attributes(attributes: dict[str, Any] | None) -> dict[str, str]:
    """Reduce SQS message attributes to a plain string mapping.

    The SQS wire shape nests each value under ``stringValue``/``StringValue``
    (Lambda uses the former, the API the latter). Flattening once here means every
    downstream reader — attribution, error extraction, the inbox — handles one
    shape instead of three. Binary values are dropped rather than stringified,
    since a base64 blob is not useful to an operator and could be large.
    """
    if not attributes:
        return {}

    flattened: dict[str, str] = {}
    for key, value in attributes.items():
        if isinstance(value, dict):
            text = value.get("stringValue") or value.get("StringValue")
        elif isinstance(value, str):
            text = value
        elif isinstance(value, int | float) and not isinstance(value, bool):
            text = str(value)
        else:
            text = None
        if text:
            flattened[key] = str(text)
    return flattened


def extract_error_code(
    *,
    body: Any = None,
    message_attributes: dict[str, str] | None = None,
) -> str | None:
    """Recover the failure code, most authoritative source first.

    Returns:
        The code, or ``None`` when the record carries no evidence. ``None`` is
        deliberately not coerced to ``"UNKNOWN"`` here: the caller passes it to the
        taxonomy, which owns what an absent code means, and a placeholder invented
        at this layer would be indistinguishable from a producer that really did
        send ``UNKNOWN``.
    """
    attributes = message_attributes or {}
    for key in _ERROR_CODE_KEYS:
        value = (attributes.get(key) or "").strip()
        if value:
            return value

    if not isinstance(body, dict):
        return None

    # Lambda asynchronous failure destination. The only failure mechanism in the
    # platform that reports a real cause, because Lambda wraps the original event
    # rather than passing it through.
    response_payload = body.get("responsePayload")
    if isinstance(response_payload, dict):
        for field in ("errorType", "errorCode", "error_code"):
            value = str(response_payload.get(field) or "").strip()
            if value:
                return value

    request_context = body.get("requestContext")
    if isinstance(request_context, dict):
        condition = str(request_context.get("condition") or "").strip()
        if condition:
            return condition

    # Deliberately NOT read: ``detail.error_code`` or a top-level ``error_code`` in
    # the body. On a redrive DLQ the body is the original message, so any such
    # field describes the event's SUBJECT, not why its consumer failed. For
    # example, a ``DlqEventReplayed`` event *about* a NO_PERMISSIONS failure that
    # is itself rejected by its consumer for an unrelated reason would be stamped
    # NO_PERMISSIONS / terminal / CRITICAL by such a fallback — wrong cause, wrong
    # retryability, wrong severity. A code is only a failure code when a failure mechanism
    # wrote it (message attributes, or a Lambda destination envelope).
    return None


def _identity_from(mapping: Any) -> str | None:
    if not isinstance(mapping, dict):
        return None
    for field in _IDENTITY_FIELDS:
        value = mapping.get(field)
        if isinstance(value, str | int | float) and not isinstance(value, bool):
            text = str(value).strip()
            if text:
                return text
    return None


def extract_dedupe_key(
    *,
    raw_body: str | None,
    body: Any = None,
    message_attributes: dict[str, str] | None = None,
) -> str:
    """Derive the identity that decides whether two failures are the same failure.

    Deliberately never falls back to the SQS message id. Every delivery gets a
    fresh one, so a message-id key would create a new row per redelivery: the
    inbox would fill with duplicates and every item would report an attempt count
    of 1 no matter how many times the work had actually failed.

    Returns:
        A non-empty identity string. Worst case this is the raw body itself, which
        is still stable across redeliveries of the same bytes.
    """
    attributes = message_attributes or {}
    for key in _DEDUPE_KEYS:
        value = (attributes.get(key) or "").strip()
        if value:
            return value

    if isinstance(body, dict):
        identity = _identity_from(body.get("detail")) or _identity_from(body)
        if identity:
            return identity

    if body is not None:
        # Canonical encoding — sorted keys and fixed separators — so dict ordering
        # cannot change the identity between runtimes or between Python versions.
        try:
            return json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
        except (TypeError, ValueError):
            pass

    return (raw_body or "").strip() or "EMPTY_MESSAGE"


def truncate_payload(raw: str | None) -> tuple[str, bool]:
    """Bound the stored payload, reporting whether it was cut.

    Truncating loses the ability to replay, which is a real cost — but the
    alternative is a ``ValidationException`` on a 400 KB item, which loses the
    record entirely and takes the message with it when the batch is not retried.
    A partial record that says "too large to replay, here is the beginning" is
    strictly more useful than no record.

    Returns:
        ``(payload, was_truncated)``. Truncation is done on bytes, then decoded
        with ``errors="ignore"`` so a cut through the middle of a multi-byte
        character cannot make the stored value undecodable.
    """
    if not raw:
        return "", False

    encoded = raw.encode("utf-8")
    if len(encoded) <= MAX_STORED_PAYLOAD_BYTES:
        return raw, False

    return encoded[:MAX_STORED_PAYLOAD_BYTES].decode("utf-8", errors="ignore"), True


def extract_failure(
    *,
    raw_body: str | None,
    message_attributes: dict[str, Any] | None = None,
) -> ExtractedFailure:
    """Recover everything storable from one dead-lettered record.

    Args:
        raw_body: The SQS record body, exactly as delivered.
        message_attributes: The record's message attributes, in any shape.

    Returns:
        An :class:`ExtractedFailure`. This never raises: a record that cannot be
        understood still has to be stored, because an unintelligible failure is
        the one an operator most needs to see.
    """
    attributes = flatten_message_attributes(message_attributes)
    body = parse_body(raw_body)
    payload, truncated = truncate_payload(raw_body)
    transport = is_transport_failure(attributes)

    return ExtractedFailure(
        error_code=extract_error_code(body=body, message_attributes=attributes),
        dedupe_key=extract_dedupe_key(raw_body=raw_body, body=body, message_attributes=attributes),
        payload=payload,
        payload_truncated=truncated,
        message_attributes=attributes,
        transport=transport,
        rule_arn=(attributes.get("RULE_ARN") or None) if transport else None,
        target_arn=(attributes.get("TARGET_ARN") or None) if transport else None,
    )


def is_transport_failure(message_attributes: dict[str, str] | None) -> bool:
    """Whether a dead-lettered record is an EventBridge rule-target delivery failure.

    EventBridge stamps ``RULE_ARN``/``TARGET_ARN``/``ERROR_CODE`` on a record it
    could not deliver to the rule's target; a record redriven by SQS from the
    consumer's main queue carries none of them. ``RULE_ARN`` is the discriminator
    — nothing else in the platform sets it.
    """
    return bool((message_attributes or {}).get("RULE_ARN"))


#: Source and detail-type prefix of the events the escalator and the inbox publish.
#: Mirrors ``PlatformObservability.EVENT_SOURCE`` and the ``DlqEvent*`` detail types;
#: the CDK constants package is not importable from a Lambda.
_PLATFORM_EVENT_SOURCE = "media-lake.platform"
_DLQ_EVENT_PREFIX = "DlqEvent"


def is_own_escalation_event(body: Any) -> bool:
    """Whether a dead-lettered message is itself a DLQ notification event.

    The escalator announces every failure it stores. If that announcement is in turn
    dead-lettered by a consumer, announcing the failure of an announcement feeds the
    queue the failure came from, and the cycle never ends: every pass makes a new
    event id, so nothing converges. The record is still stored for the operator; it
    is only the announcement that must stop here.

    True when the body is an EventBridge envelope from the platform source with a
    ``DlqEvent*`` detail type, or when its ``detail`` already carries a positive
    ``escalation_depth`` (an escalation of an escalation by any other name).
    """
    if not isinstance(body, dict):
        return False
    if body.get("source") == _PLATFORM_EVENT_SOURCE and str(
        body.get("detail-type") or ""
    ).startswith(_DLQ_EVENT_PREFIX):
        return True
    detail = body.get("detail")
    depth = detail.get("escalation_depth") if isinstance(detail, dict) else None
    return isinstance(depth, int) and not isinstance(depth, bool) and depth >= 1
