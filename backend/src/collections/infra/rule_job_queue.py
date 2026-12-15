"""The queue of rule jobs: the saved-match consumer's own SQS queue.

A rule delete queues its job from the API; a sweep or delete that runs out of time queues its own
continuation from the worker. The message has the shape of an EventBridge envelope
(``detail-type``, ``source``, ``detail``) so the consumer reads every record the same way.
"""

from __future__ import annotations

import os
from typing import Any

from shared_utilities.sqs_send import send_message

#: ``detail-type`` and ``source`` of a rule job message.
RULE_JOB = "CollectionRuleJob"
JOB_SOURCE = "media-lake.collections"

QUEUE_URL_ENV = "COLLECTIONS_SAVED_MATCH_QUEUE_URL"


def queue_url_from_arn(arn: str) -> str:
    """``https://sqs.{region}.amazonaws.com/{account}/{name}`` of a queue ARN."""
    _, _, _, region, account, name = arn.split(":", 5)
    return f"https://sqs.{region}.amazonaws.com/{account}/{name}"


class SqsJobQueue:
    """Sends rule job messages to one queue."""

    def __init__(self, queue_url: str | None = None, *, client: Any = None) -> None:
        self._url = queue_url or os.environ.get(QUEUE_URL_ENV, "")
        self._client = client

    @property
    def _sqs(self) -> Any:
        if self._client is None:
            import boto3

            self._client = boto3.client("sqs")
        return self._client

    def send(
        self, tenant_id: str, collection_id: str, rule_id: str, job: str, *, delay: int = 0
    ) -> None:
        if not self._url:
            raise RuntimeError(f"{QUEUE_URL_ENV} is not set")
        send_message(
            self._url,
            {
                "detail-type": RULE_JOB,
                "source": JOB_SOURCE,
                "detail": {
                    "tenant_id": tenant_id,
                    "collection_id": collection_id,
                    "rule_id": rule_id,
                    "job": job,
                },
            },
            tenant_id=tenant_id,
            delay_seconds=max(0, min(int(delay), 900)),
            client=self._sqs,
        )
