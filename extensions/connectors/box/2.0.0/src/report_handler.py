"""Box connector 2.0.0: the report function.

One file per queue message: ``{"fileId", "attempt"}``. The copy function sends the first one
15 seconds after a copy lands. The function looks the asset up by the copy's key under the connector's own root (the
ingest function registers it a little after the copy) and reports the file's Box facts to it
(:mod:`facts`). While the asset is not there it sends itself the next message, delayed by
15, 30, 60, 120, 300, 600 and 900 seconds, and then 900 seconds again, until the file's
``FACTS#`` marker is 2 days old: then it gives up and records the error on the ``FILE#`` row
(:func:`facts.give_up`).

The ``FACTS#`` marker stays the source of truth. A message for a file with no marker has
nothing to do (the scheduled check or a webhook reported it already). The scheduled check
still works every marker, so a lost message costs time, not the report.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import config as cfg
import facts
from context import Ctx
from platform_api import Platform, from_environment
from state import FACTS_PREFIX, Rows

try:
    from aws_lambda_powertools import Logger

    logger = Logger(service="box-connector-report")
except ImportError:  # pragma: no cover
    logger = logging.getLogger(__name__)

#: Seconds to wait before the next look, by the message's ``attempt`` (the last repeats).
DELAYS = (15, 30, 60, 120, 300, 600, 900)


def delay_for(attempt: int) -> int:
    return DELAYS[max(0, min(attempt, len(DELAYS) - 1))]


class ReportRun:
    """One message's work; its collaborators are injectable for tests."""

    def __init__(
        self,
        *,
        rows: Rows,
        platform: Platform,
        settings: cfg.Settings,
        client: Any,
        send: Callable[[dict[str, Any], int], None],
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.rows = rows
        self.platform = platform
        self.settings = settings
        self.client = client
        self.send = send
        self.now = now

    def run(self, message: dict[str, Any]) -> str:
        """Answers ``done``, ``requeued``, ``given_up`` or ``skipped``."""
        file_id = str(message["fileId"])
        raw_attempt = message.get("attempt")
        attempt = raw_attempt if isinstance(raw_attempt, int) and raw_attempt > 0 else 0
        now = self.now()
        if self.rows.closing(now):
            return "skipped"  # the connector is being deleted
        marker = self.rows.get(f"{FACTS_PREFIX}{file_id}")
        if marker is None:
            return "done"  # nothing is waiting to be reported
        row = self.rows.file(file_id)
        if row is None or not row.get("copied_version_id"):
            self.rows.delete(f"{FACTS_PREFIX}{file_id}")
            return "skipped"
        ctx = Ctx(
            rows=self.rows,
            client=self.client,
            settings=self.settings,
            send_copy=lambda _message, _delay: None,
            now=self.now,
        )
        outcome, code = facts.attempt_report(ctx, self.platform, row)
        if outcome == "done":
            self.rows.delete(f"{FACTS_PREFIX}{file_id}")
            logger.info("Facts reported", extra={"file_id": file_id, "attempt": attempt})
            return "done"
        since = facts.parse_time(marker.get("since")) or now
        if now - since >= facts.GIVE_UP_AFTER:
            facts.give_up(ctx, file_id, code)
            return "given_up"
        following = attempt + 1
        self.send({"fileId": file_id, "attempt": following}, delay_for(following))
        return "requeued"


# ---------------------------------------------------------------------------- Lambda


def handler(event: Any, context: Any) -> dict[str, Any]:
    """The report queue's batch (size one). A message that cannot be read is dropped; any
    other failure is raised, so SQS delivers the message again and, after three, to its DLQ
    (the FACTS# marker and the scheduled check still report the file)."""
    import boto3
    from handler import make_client

    platform = from_environment()
    settings = cfg.load_settings(os.environ.get("CONNECTOR_CONFIG"))
    rows = Rows(
        boto3.resource("dynamodb").Table(os.environ["CONNECTORS_TABLE"]),
        os.environ["CONNECTOR_STATE_PK"],
    )
    sqs = boto3.client("sqs")
    queue_url = os.environ["REPORT_QUEUE_URL"]

    def send(message: dict[str, Any], delay: int) -> None:
        sqs.send_message(
            QueueUrl=queue_url,
            MessageBody=json.dumps(message, separators=(",", ":")),
            DelaySeconds=max(0, min(900, int(delay))),
        )

    run = ReportRun(
        rows=rows,
        platform=platform,
        settings=settings,
        client=make_client(platform, settings),
        send=send,
    )
    outcomes: list[str] = []
    for record in event.get("Records", []):
        try:
            message = json.loads(record["body"])
            message["fileId"]  # noqa: B018 — shape check
        except (ValueError, KeyError, TypeError):
            logger.error("Report message dropped: unreadable")
            continue
        outcomes.append(run.run(message))
    return {"outcomes": outcomes}
