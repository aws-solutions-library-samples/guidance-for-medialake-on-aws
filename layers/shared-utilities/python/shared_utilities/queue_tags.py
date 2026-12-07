"""Managed-queue discovery tags, for queues created at runtime.

Most of the platform's queues are declared in CDK and tagged by the
``ManagedQueue`` construct. Connector ingestion queues are not: they are created
by ``CreateQueue`` calls at connector-provisioning time, one pair per connector,
so there is no synth-time site to tag. They are also, in aggregate, the largest
population of queues in a busy account — a hundred connectors is two hundred
queues.

If those queues carry no discovery tags, the observability read path finds every
platform queue and none of the tenants' — which is exactly backwards, because a
connector queue backing up is the failure an operator most wants to see.

This module is the runtime half of the tag vocabulary. It is a deliberate
duplicate of ``PlatformObservability`` in ``infra/constants/_services/
observability.py``: a Lambda cannot import the CDK constants package, and these
are fixed literals with no deploy variance, so an environment variable would add
per-function wiring and a cold-start failure mode to carry a constant. The
duplication is kept honest by ``infra/tests/test_queue_tag_parity.py``, which
loads both modules and diffs every key and value. That test is the only thing
keeping the two in step, in the same way ``test_health.py`` is for the health
vocabulary.

Deliberately dependency-free: no boto3, no Powertools, nothing but the standard
library, so the parity test can load it by absolute path without a layer
environment.
"""

from __future__ import annotations

__all__ = [
    "DLQ_KIND_DELIVERY_FAILURE",
    "DLQ_KIND_LAMBDA_FAILURE",
    "DLQ_KIND_REDRIVE",
    "TAG_DLQ_KIND",
    "TAG_DOMAIN",
    "TAG_MANAGED",
    "TAG_REPLAY_TARGET",
    "TAG_ROLE",
    "TAG_ROLE_DLQ",
    "TAG_ROLE_MAIN",
    "dlq_tags",
    "main_queue_tags",
]

#: Marks a queue as platform-managed. The discovery filter for the read path.
TAG_MANAGED = "medialake:managed-queue"

#: ``main`` or ``dlq`` — pairs a queue with its dead-letter queue without name
#: parsing.
TAG_ROLE = "medialake:queue-role"
TAG_ROLE_MAIN = "main"
TAG_ROLE_DLQ = "dlq"

#: Owning domain, so health is attributed to a service rather than to a queue
#: name an operator has to decode.
TAG_DOMAIN = "medialake:domain"

#: On a DLQ: the **name** of the queue a replayed message goes back to. The name
#: rather than the URL — see the note on the CDK constant; runtime queues follow
#: the same convention so replay has one code path, not two.
TAG_REPLAY_TARGET = "medialake:replay-target"

#: ``redrive`` (an SQS dead-letter target, replay by re-sending) or
#: ``lambda-failure`` (a Lambda async failure destination, no partner queue).
TAG_DLQ_KIND = "medialake:dlq-kind"
DLQ_KIND_REDRIVE = "redrive"
DLQ_KIND_LAMBDA_FAILURE = "lambda-failure"
#: An EventsV2 subscriber's dead-letter queue: failure records, nothing to replay.
DLQ_KIND_DELIVERY_FAILURE = "delivery-failure"


def main_queue_tags(*, domain: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    """Discovery tags for a runtime-created main queue.

    Args:
        domain: Owning domain, e.g. ``"connectors"``.
        extra: Additional tags merged in last, so a caller's own tags win. Use for
            the caller's existing identity tags (connector id, tenant id).

    Returns:
        Tag dict ready for ``CreateQueue(tags=...)``.
    """
    tags = {
        TAG_MANAGED: "true",
        TAG_ROLE: TAG_ROLE_MAIN,
        TAG_DOMAIN: domain,
    }
    if extra:
        tags.update(extra)
    return tags


def dlq_tags(
    *,
    domain: str,
    replay_target: str | None = None,
    kind: str = DLQ_KIND_REDRIVE,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    """Discovery tags for a runtime-created dead-letter queue.

    Args:
        domain: Owning domain, e.g. ``"connectors"``.
        replay_target: Name of the queue a replayed message goes back to. Omit for
            a DLQ with no partner queue, which is what tells the inbox to offer
            inspect and discard rather than replay.
        kind: :data:`DLQ_KIND_REDRIVE` or :data:`DLQ_KIND_LAMBDA_FAILURE`.
        extra: Additional tags merged in last.

    Returns:
        Tag dict ready for ``CreateQueue(tags=...)``.
    """
    tags = {
        TAG_MANAGED: "true",
        TAG_ROLE: TAG_ROLE_DLQ,
        TAG_DOMAIN: domain,
        TAG_DLQ_KIND: kind,
    }
    if replay_target:
        tags[TAG_REPLAY_TARGET] = replay_target
    if extra:
        tags.update(extra)
    return tags
