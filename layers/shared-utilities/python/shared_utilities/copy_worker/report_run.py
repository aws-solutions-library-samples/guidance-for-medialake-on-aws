"""What only the store knows about a copy, reported to its asset (the report function).

The Assets service records an object's name, path and modified time as the asset's source
facts, writes the asset's Original location from ``location`` (the object's name, its
version and whether the store still has it) and applies the effects of a removal itself
(keep the asset and mark it, or move it to the trash), so this worker needs no right to
change or delete an asset. Only the worker of the connector recorded as the asset's source
may report.

The asset is registered by the connector's ingest function after the copy lands, so a
report can be due before there is an asset. A ``FACTS#{fileId}`` marker holds it until there
is. The report function looks the asset up by the copy's key under the connector's own root
and reports. While the asset is not there it sends itself the next message, delayed by 15,
30, 60, 120, 300, 600 and 900 seconds, and then 900 seconds again, until the marker is
2 days old: then it gives up and records the error on the ``FILE#`` row. The scheduled
check (:func:`report_pending`) still works every marker, so a lost message costs time, not
the report.
"""

from __future__ import annotations

import json
import logging
import os
import posixpath
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from botocore.exceptions import ClientError

from shared_utilities.sqs_send import send_message

from .objects import Ctx
from .platform_api import Platform
from .settings import Settings
from .state import FACTS_PREFIX, FILE_PREFIX, REMOVED, Rows, now_iso, parse_time
from .store import ObjectFacts, ObjectStore

logger = logging.getLogger(__name__)

#: Seconds to wait before the next look, by the message's ``attempt`` (the last repeats).
DELAYS = (15, 30, 60, 120, 300, 600, 900)
#: Markers worked per tick.
MAX_PER_TICK = 50
#: A marker still unreported after this long is dropped (the asset was never registered:
#: the duplicate review rejected the copy, say).
GIVE_UP_AFTER = timedelta(days=2)
#: Waits between tries while the asset is not registered yet (seconds, by attempts).
_BACKOFF = (0, 30, 60, 120, 300, 600)
#: The ``FILE#`` field that records an asset update that gave up: ``{code, message, at}``.
ERROR_FIELD = "asset_update_error"
ASSET_NOT_FOUND = "ASSET_NOT_FOUND"
ASSET_UPDATE_FAILED = "ASSET_UPDATE_FAILED"
#: The most given-up updates one ``asset_update_retry`` action queues again.
MAX_RETRIES_PER_CALL = 200

_MESSAGES = {
    ASSET_NOT_FOUND: "The asset was not found after 2 days, so its source facts were not reported.",
    ASSET_UPDATE_FAILED: "Reporting the source facts to the asset kept failing for 2 days.",
}


def delay_for(attempt: int) -> int:
    return DELAYS[max(0, min(attempt, len(DELAYS) - 1))]


# ------------------------------------------------------------------------ the body


def original_location(name: str, version_id: str, state: str) -> dict[str, str]:
    """The ``location`` block of a report: the object's name, its version and whether the
    store still has it. The Assets service writes the asset's Original location from it."""
    location = {"key": name, "state": state}
    if version_id:
        location["versionId"] = version_id
    return location


def facts_body(
    row: dict[str, Any], facts: ObjectFacts, *, version_id: str | None = None
) -> dict[str, Any]:
    """The report for an object the store still has (camelCase, as the route takes it)."""
    name = facts.name
    base = posixpath.basename(name.rstrip("/")) or name
    folder = posixpath.dirname(name.rstrip("/"))
    version = version_id or str(row.get("copied_version_id") or facts.version)
    body: dict[str, Any] = {
        "fileId": str(row["file_id"]),
        "name": base[:1024],
        "path": ("/" + folder)[:4096],
        "followName": True,
        "versionId": version,
        "location": original_location(name, version, "available"),
    }
    if facts.modified:
        body["sourceModifiedAt"] = facts.modified
    if row.get("removed_reported"):
        body["removedAtSource"] = False  # it came back: clear the mark
    return body


def removal_body(row: dict[str, Any], settings: Settings) -> dict[str, Any]:
    name = str(row["name"])
    return {
        "fileId": str(row["file_id"]),
        "removedAtSource": True,
        "onRemoved": settings.on_source_delete,
        "location": original_location(name, str(row.get("copied_version_id") or ""), "deleted"),
    }


# --------------------------------------------------------------------- one report


def attempt_report(ctx: Ctx, platform: Any, row: dict[str, Any]) -> tuple[str, str]:
    """One try to report an object: ``("done", "")`` or ``("retry", code)``, ``code`` being
    what a give-up would record. Never raises."""
    try:
        outcome = _report_one(ctx, platform, row)
    except Exception as exc:
        logger.warning(
            "Facts not reported",
            extra={"key": str(row.get("name")), "error_type": type(exc).__name__},
        )
        return "retry", ASSET_UPDATE_FAILED
    return outcome, ("" if outcome == "done" else ASSET_NOT_FOUND)


def _report_one(ctx: Ctx, platform: Any, row: dict[str, Any]) -> str:
    file_id = str(row["file_id"])
    # The copy is registered under this connector's own root (its landing bucket's), so the
    # asset is found by this connector's own id and the copy's key (the object's name).
    asset_id = row.get("asset_id") or platform.find_asset(
        platform.connector_id, str(row.get("key") or row["name"])
    )
    if not asset_id:
        return "retry"
    removed = row.get("status") == REMOVED
    if removed:
        body = removal_body(row, ctx.settings)
    else:
        facts = ctx.store.describe(str(row["name"]))
        if facts is None:
            body = removal_body(row, ctx.settings)
            removed = True
        else:
            body = facts_body(row, facts)
    result = platform.put_source_facts(str(asset_id), body)
    if result == "missing":
        return "retry"
    sets: dict[str, Any] = {"asset_id": str(asset_id)}
    removes: list[str] = []
    if removed:
        sets["removed_reported"] = True
    elif row.get("removed_reported"):
        removes.append("removed_reported")
    if row.get(ERROR_FIELD):
        removes.append(ERROR_FIELD)
    ctx.rows.update_file(file_id, sets, removes=removes)
    return "done"


def give_up(ctx: Ctx, file_id: str, code: str) -> None:
    """Stop trying: drop the marker and leave the reason on the ``FILE#`` row (``code`` and
    the time), where ``stats`` counts it and ``asset_update_retry`` finds it."""
    ctx.rows.delete(f"{FACTS_PREFIX}{file_id}")
    try:
        ctx.rows.update_file(
            file_id,
            {
                ERROR_FIELD: {
                    "code": code,
                    "message": _MESSAGES.get(code, code),
                    "at": now_iso(ctx.now()),
                }
            },
            condition="attribute_exists(PK)",
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise
    logger.warning("Facts dropped: no asset to report to", extra={"code": code})


def report_pending(ctx: Ctx, platform: Any, *, limit: int = MAX_PER_TICK) -> dict[str, int]:
    """The scheduled check: report the facts of up to ``limit`` marked objects."""
    counts = {"reported": 0, "waiting": 0, "dropped": 0}
    now = ctx.now()
    worked = 0
    for marker in ctx.rows.query(FACTS_PREFIX):
        if worked >= limit:
            break
        file_id = str(marker["file_id"])
        sk = f"{FACTS_PREFIX}{file_id}"
        row = ctx.rows.file(file_id)
        since = parse_time(marker.get("since")) or now
        if row is None or not row.get("copied_version_id"):
            ctx.rows.delete(sk)
            counts["dropped"] += 1
            continue
        attempts = int(marker.get("attempts") or 0)
        due = parse_time(marker.get("next_at"))
        if due is not None and now < due:
            counts["waiting"] += 1
            continue
        worked += 1
        outcome, code = attempt_report(ctx, platform, row)
        if outcome == "done":
            ctx.rows.delete(sk)
            counts["reported"] += 1
        elif now - since >= GIVE_UP_AFTER:
            give_up(ctx, file_id, code)
            counts["dropped"] += 1
        else:
            wait = _BACKOFF[min(attempts, len(_BACKOFF) - 1)]
            ctx.rows.update(
                sk,
                sets={
                    "attempts": attempts + 1,
                    "next_at": now_iso(now + timedelta(seconds=wait)),
                },
            )
            counts["waiting"] += 1
    return counts


def retry_given_up(
    ctx: Ctx,
    *,
    limit: int = MAX_RETRIES_PER_CALL,
) -> dict[str, Any]:
    """Queue the given-up asset updates again: clear each row's error, mark its facts anew
    (a fresh 2 days) and, when there is a report queue, send it a message at once."""
    queued = 0
    more = False
    for row in ctx.rows.query(FILE_PREFIX):
        if not isinstance(row.get(ERROR_FIELD), dict):
            continue
        if queued >= limit:
            more = True
            break
        file_id = str(row["file_id"])
        ctx.rows.mark_facts(file_id, ctx.now())
        ctx.rows.update_file(file_id, {}, removes=(ERROR_FIELD,))
        if ctx.send_report is not None:
            ctx.send_report({"fileId": file_id, "attempt": 0}, 0)
        queued += 1
    return {"requeued": queued, "more": more}


# ------------------------------------------------------------------------ the function


class ReportRun:
    """One message's work; its collaborators are injectable for tests."""

    def __init__(
        self,
        *,
        rows: Rows,
        platform: Platform,
        settings: Settings,
        store: ObjectStore,
        send: Callable[[dict[str, Any], int], None],
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.rows = rows
        self.platform = platform
        self.settings = settings
        self.store = store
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
            store=self.store,
            settings=self.settings,
            send_copy=lambda _message, _delay: None,
            now=self.now,
        )
        outcome, code = attempt_report(ctx, self.platform, row)
        if outcome == "done":
            self.rows.delete(f"{FACTS_PREFIX}{file_id}")
            logger.info("Facts reported", extra={"attempt": attempt})
            return "done"
        since = parse_time(marker.get("since")) or now
        if now - since >= GIVE_UP_AFTER:
            give_up(ctx, file_id, code)
            return "given_up"
        following = attempt + 1
        self.send({"fileId": file_id, "attempt": following}, delay_for(following))
        return "requeued"


def handle_queue_event(
    event: Any,
    *,
    settings: Settings,
    make_store: Callable[[Platform, Settings], ObjectStore],
    platform: Platform | None = None,
) -> dict[str, Any]:
    """The report queue's batch (size one). A message that cannot be read is dropped; any
    other failure is raised, so SQS delivers the message again and, after three, to its DLQ
    (the ``FACTS#`` marker and the scheduled check still report the object)."""
    import boto3

    from .platform_api import from_environment

    platform = platform or from_environment()
    rows = Rows(
        boto3.resource("dynamodb").Table(os.environ["CONNECTORS_TABLE"]),
        os.environ["CONNECTOR_STATE_PK"],
    )
    sqs = boto3.client("sqs")
    queue_url = os.environ["REPORT_QUEUE_URL"]

    def send(message: dict[str, Any], delay: int) -> None:
        send_message(
            queue_url,
            json.dumps(message, separators=(",", ":")),
            tenant_id=platform.tenant_id,
            delay_seconds=max(0, min(900, int(delay))),
            client=sqs,
        )

    run = ReportRun(
        rows=rows,
        platform=platform,
        settings=settings,
        store=make_store(platform, settings),
        send=send,
    )
    outcomes: list[str] = []
    for record in event.get("Records", []):
        try:
            message = json.loads(record["body"])
            message["fileId"]
        except (ValueError, KeyError, TypeError):
            logger.error("Report message dropped: unreadable")
            continue
        outcomes.append(run.run(message))
    return {"outcomes": outcomes}
