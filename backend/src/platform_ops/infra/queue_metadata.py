"""Resolve a dead-letter queue's identity from its tags.

One escalator Lambda serves every dead-letter queue in the platform. That is the
whole reason it exists — the alternative is a per-domain escalator, which is how 20
of 22 domains ended up with no consumer at all. But it means the function cannot be
told which queue it is reading from through configuration: environment variables
are per-function, and there is one function.

So the queue tells it. ``ManagedQueue`` stamps ``medialake:domain``,
``medialake:queue-role``, ``medialake:dlq-kind`` and ``medialake:replay-target``
onto every dead-letter queue it creates, and the escalator reads them from the
record's ``eventSourceARN``. A queue deployed tomorrow is understood with no code
change here, and a queue that somehow has no tags is still escalated — under the
``unknown`` domain, which is visible and wrong rather than invisible.

**Why the replay target is a name, not a URL.** The tag holds a queue *name*
because tagging a dead-letter queue with its partner's URL makes the CloudFormation
template undeployable: the URL is a ``Ref`` to the main queue, and the main queue
already depends on the dead-letter queue through its redrive policy, so the two
references form a cycle. The name is a plain string the construct computes itself.

Resolving that name back to a URL needs no API call. Queue URLs have a fixed shape,
``https://sqs.{region}.amazonaws.com/{account}/{name}``, and a dead-letter queue's
own ARN supplies both the region and the account — and its replay target is always
in the same account and region, being the queue it dead-letters for. So the URL is
arithmetic, not a lookup. That removes a ``GetQueueUrl`` call per queue, the IAM
permission for it, and a failure mode on the path where failing means losing the
record of a lost message.

One ``ListQueueTags`` call per queue per warm container is all that remains, and it
is cached for the container's lifetime: tags do not change without a deployment, and
a deployment replaces the container, so there is no staleness window worth
invalidating.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import boto3
from aws_lambda_powertools import Logger

logger = Logger(child=True)

__all__ = [
    "TAG_DLQ_KIND",
    "TAG_DOMAIN",
    "TAG_REPLAY_TARGET",
    "TAG_ROLE",
    "UNKNOWN_DOMAIN",
    "QueueMetadata",
    "QueueMetadataResolver",
    "queue_name_from_arn",
    "queue_url_from_arn",
]

TAG_DOMAIN = "medialake:domain"
TAG_ROLE = "medialake:queue-role"
TAG_DLQ_KIND = "medialake:dlq-kind"
TAG_REPLAY_TARGET = "medialake:replay-target"

#: Domain recorded when a queue carries no ``medialake:domain`` tag. A real value
#: rather than an empty string so the item still groups, still appears in the
#: per-domain view, and is obviously wrong to whoever looks at it.
UNKNOWN_DOMAIN = "unknown"


@dataclass(frozen=True)
class QueueMetadata:
    """What a dead-letter queue's tags say about it.

    Attributes:
        queue_name: The dead-letter queue's own name, from its ARN.
        domain: Owning domain, or :data:`UNKNOWN_DOMAIN`.
        dlq_kind: ``redrive`` or ``lambda-failure``. Decides whether replay is even
            a meaningful action — a Lambda failure destination has no partner queue
            to send anything back to.
        replay_target_name: The queue a replayed message goes back to, or ``""``.
        replay_target_url: The same queue as a URL, or ``""`` when there is none.
    """

    queue_name: str
    domain: str
    dlq_kind: str
    replay_target_name: str
    replay_target_url: str


def queue_name_from_arn(arn: str) -> str:
    """Last ARN segment. SQS queue names cannot contain ``:``, so this is exact."""
    return arn.rsplit(":", 1)[-1] if arn else ""


def queue_url_from_arn(arn: str, queue_name: str | None = None) -> str:
    """Build a queue URL from an ARN, optionally substituting a different queue name.

    The substitution is how a replay target's URL is derived: same region, same
    account, different queue. Returns ``""`` for an ARN that does not have the
    expected six segments, so a malformed ARN degrades rather than raising on the
    escalation path.
    """
    parts = (arn or "").split(":")
    if len(parts) < 6:
        return ""
    region, account = parts[3], parts[4]
    name = queue_name or parts[5]
    if not (region and account and name):
        return ""
    return f"https://sqs.{region}.amazonaws.com/{account}/{name}"


class QueueMetadataResolver:
    """Cached tag lookups for dead-letter queues.

    Args:
        sqs_client: Injectable for tests; defaults to a module-level client.
    """

    def __init__(self, sqs_client: Any = None) -> None:
        self._sqs = sqs_client or boto3.client("sqs")
        self._cache: dict[str, QueueMetadata] = {}

    def resolve(self, queue_arn: str) -> QueueMetadata:
        """Return metadata for the dead-letter queue identified by ``queue_arn``.

        Never raises. A tag lookup that fails degrades to an unknown domain and an
        empty replay target, because escalation must not depend on a second AWS call
        succeeding — a transient SQS error would otherwise turn into a permanently
        lost failure record.
        """
        cached = self._cache.get(queue_arn)
        if cached is not None:
            return cached

        resolved = self._load(queue_arn)
        self._cache[queue_arn] = resolved
        return resolved

    def _load(self, queue_arn: str) -> QueueMetadata:
        queue_name = queue_name_from_arn(queue_arn)
        tags = self._tags_for(queue_arn)

        replay_target_name = (tags.get(TAG_REPLAY_TARGET) or "").strip()
        domain = (tags.get(TAG_DOMAIN) or "").strip() or UNKNOWN_DOMAIN

        if domain == UNKNOWN_DOMAIN:
            # Worth a warning rather than silence: it means either the queue was
            # created outside ManagedQueue, or the escalator is missing
            # sqs:ListQueueTags. Both are fixable, and neither is diagnosable from
            # the stored item alone.
            logger.warning(
                "Dead-letter queue has no domain tag; escalating as unknown",
                extra={"queue_name": queue_name},
            )

        return QueueMetadata(
            queue_name=queue_name,
            domain=domain,
            dlq_kind=(tags.get(TAG_DLQ_KIND) or "").strip(),
            replay_target_name=replay_target_name,
            replay_target_url=(
                queue_url_from_arn(queue_arn, replay_target_name) if replay_target_name else ""
            ),
        )

    def _tags_for(self, queue_arn: str) -> dict[str, str]:
        """Read the queue's tags. ``ListQueueTags`` takes a URL, which is derivable."""
        url = queue_url_from_arn(queue_arn)
        if not url:
            return {}
        try:
            return self._sqs.list_queue_tags(QueueUrl=url).get("Tags", {}) or {}
        except Exception as exc:  # noqa: BLE001 - degrade, never fail escalation
            logger.warning(
                "Could not read dead-letter queue tags",
                extra={"queue_arn": queue_arn, "error": str(exc)},
            )
            return {}
