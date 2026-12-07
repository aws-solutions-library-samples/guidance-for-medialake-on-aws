"""Resolve which tenant owns a dead-lettered message — pure, no I/O.

Attribution is the difference between an inbox and a pile. A stored failure that
cannot be attributed is visible only to platform administrators, which means the
tenant whose work was actually lost never learns it happened. So this runs on every
escalation, and when it fails the escalator emits a metric rather than shrugging.

The order below is not arbitrary — it goes from most trustworthy to least:

1. **SQS message attributes.** The envelope, stamped by
   ``shared_utilities.sqs_send``. Most trustworthy because it survives every
   payload shape, including third-party ones nobody controls: an EventBridge S3
   notification, a partner webhook, a Step Functions status change. This is why the
   send helper requires ``tenant_id`` with no default.
2. **EventBridge detail.** ``detail.tenant_id`` and its camelCase spelling. The
   platform's own event envelope carries it, so it is reliable for domain events —
   just not for anything AWS generated.
3. **Anywhere in the body.** A bounded recursive search for a tenant-ish key. This
   is a concession, not a design: it exists because some payloads predate the
   convention. It is depth- and breadth-limited so a hostile or pathological
   payload cannot turn attribution into a CPU sink.
4. **Give up.** Return ``None``, which the caller turns into the ``PLATFORM``
   partition. Explicitly, and measurably, rather than guessing.

A note on what is deliberately *not* here: there is no inference from the queue
name or the domain. A queue is not tenant-scoped in this platform — one
``index-assets`` queue carries every tenant's work — so deriving a tenant from it
would be a fabrication, and a fabricated attribution is worse than none. It would
put one tenant's failed payload in another tenant's inbox.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "TENANT_KEYS",
    "extract_tenant_id",
    "tenant_from_body",
    "tenant_from_message_attributes",
]

#: Key spellings treated as a tenant id. Both cases because the platform stores
#: ``snake_case`` internally and serializes ``camelCase`` on the wire, so a message
#: body can legitimately carry either.
TENANT_KEYS: tuple[str, ...] = ("tenant_id", "tenantId")

# Bounds on the last-resort body search. Deep enough for a realistically nested
# event envelope, shallow enough that a deliberately nested payload cannot make
# escalation expensive — the escalator runs on the failure path, where being slow
# means the backlog grows while we look.
_MAX_DEPTH = 6
_MAX_NODES = 512


def _clean(value: Any) -> str | None:
    """Coerce a candidate to a usable tenant id, or ``None``.

    Rejects empty and whitespace-only strings, and the literal strings ``"none"``
    and ``"null"``, which appear in practice when a producer formats an absent
    value with ``str()`` instead of omitting the field. Treating those as a tenant
    id would file a failure under a tenant named "None".
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip()
    elif isinstance(value, int | float):
        text = str(value)
    else:
        return None
    if not text or text.lower() in {"none", "null"}:
        return None
    return text


def tenant_from_message_attributes(attributes: dict[str, Any] | None) -> str | None:
    """Read the tenant from SQS message attributes.

    Accepts both the raw SQS wire shape (``{"tenant_id": {"StringValue": "t-1"}}``)
    and an already-flattened mapping, because a Lambda SQS event delivers the
    former while a replayed or hand-built message may carry the latter.
    """
    if not attributes:
        return None
    for key in TENANT_KEYS:
        raw = attributes.get(key)
        if raw is None:
            continue
        if isinstance(raw, dict):
            candidate = _clean(raw.get("StringValue") or raw.get("stringValue"))
        else:
            candidate = _clean(raw)
        if candidate:
            return candidate
    return None


def tenant_from_body(body: Any) -> str | None:
    """Search a decoded message body for a tenant id.

    Checks ``detail`` before the top level: an EventBridge envelope puts the
    platform's own ``tenant_id`` inside ``detail``, while the top level belongs to
    AWS and any tenant-looking key there is coincidence.

    Falls back to a bounded breadth-first walk, which is how a tenant buried in a
    nested payload is still found without recursing without limit.
    """
    if not isinstance(body, dict):
        return None

    detail = body.get("detail")
    if isinstance(detail, dict):
        for key in TENANT_KEYS:
            candidate = _clean(detail.get(key))
            if candidate:
                return candidate

    for key in TENANT_KEYS:
        candidate = _clean(body.get(key))
        if candidate:
            return candidate

    return _search(body)


def _search(root: dict[str, Any]) -> str | None:
    """Bounded breadth-first search for a tenant key at any depth.

    Breadth-first rather than depth-first so a shallow match wins: the shallower a
    tenant id sits, the more likely it is the message's own subject rather than an
    incidental reference to some other tenant nested inside a payload.
    """
    queue: list[tuple[Any, int]] = [(root, 0)]
    visited = 0

    while queue:
        node, depth = queue.pop(0)
        visited += 1
        if visited > _MAX_NODES or depth > _MAX_DEPTH:
            return None

        if isinstance(node, dict):
            for key in TENANT_KEYS:
                candidate = _clean(node.get(key))
                if candidate:
                    return candidate
            queue.extend(
                (value, depth + 1) for value in node.values() if isinstance(value, dict | list)
            )
        elif isinstance(node, list):
            queue.extend((value, depth + 1) for value in node if isinstance(value, dict | list))

    return None


def extract_tenant_id(
    *,
    message_attributes: dict[str, Any] | None = None,
    body: Any = None,
) -> str | None:
    """Resolve the owning tenant, most trustworthy source first.

    Args:
        message_attributes: SQS message attributes, raw or flattened.
        body: The decoded message body, if it parsed as JSON.

    Returns:
        The tenant id, or ``None`` when the message genuinely carries none. The
        caller must treat ``None`` as platform-scoped **and** record it — an
        unattributed item is invisible to the tenant it belongs to, so the size of
        that gap has to be measurable rather than assumed small.
    """
    return tenant_from_message_attributes(message_attributes) or tenant_from_body(body)
