"""Box connector 2.0.0: the copy function.

One file per queue message: ``{"fileId", "versionId", "sourceRef", "key", "kind", "attempt",
"syncId"?, "retryKey"?}``. The function copies the file's current Box version to ``key``
(``{fileId}/{name}``) in the connector's own landing bucket (``LANDING_BUCKET``) with the
shared copy engine (:mod:`shared_utilities.remote_copy`) and
:class:`box_source.BoxByteSource`:

* a copy is one multipart upload in 128 MiB slices, eight at once, state in a ``COPY#``
  ledger row, so a run that dies loses only its open slices;
* a run stops at 25 of its 30 minutes and queues the same message again; the next run (here
  or beside it) takes up the ledger;
* the sizes are always checked, and the whole file's SHA-1 against Box for files under
  5 GB, or for any size with ``deepVerify``;
* the object is stored in the Standard class with the copy tags
  (``contracts/source-copy-tags``): the S3 connector's worker forwards them when it registers
  the asset, which is how the Assets service knows this connector may report facts for it;
* a copy that fails is tried again later (three tries, growing waits), then left listed as
  failed with its reason. A lost Box sign-in is not the file's failure: the message waits.

Bytes and tokens are never logged; the logs name the file id, the key and the outcome.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import cleanup
import config as cfg
import files
import scope
import syncjob
from box_errors import BoxGone, BoxNotFound, BoxSignInLost
from box_source import BoxByteSource
from context import Ctx
from platform_api import NotSignedIn, Platform, from_environment
from shared_utilities.remote_copy import (
    DynamoCopyLedger,
    SourceChanged,
    copy_to_s3,
)
from shared_utilities.remote_copy.runner import (
    DEFAULT_PARALLELISM,
    DEFAULT_STOP_MARGIN_SECONDS,
    STATUS_DONE,
    STATUS_RUNNING,
)
from shared_utilities.source_copy_tags import SourceCopyTags, build_source_copy_tags
from state import COPIED, FAILED, Rows, now_iso

try:
    from aws_lambda_powertools import Logger

    logger = Logger(service="box-connector-copy")
except ImportError:  # pragma: no cover
    logger = logging.getLogger(__name__)

#: How many times a file is tried before it is left failed.
MAX_ATTEMPTS = 3
#: Waits before the next try, by the number of failures so far (seconds; SQS caps at 900).
RETRY_DELAYS = (60, 300, 900)
#: How long a message waits while the Box sign-in is lost.
SIGN_IN_WAIT_SECONDS = 300
SOURCE_SYSTEM = "box"
#: How long after a copy lands the report function first looks for its asset (seconds).
REPORT_FIRST_DELAY_SECONDS = 15


def _ledger_id(file_id: str, version_id: str, attempt: int) -> str:
    """One ledger row per file version, and a fresh one for each retry (a failed copy's
    row is final)."""
    base = scope.copy_id(file_id, version_id)
    return f"{base}-r{attempt}" if attempt else base


def _copy_error_reason(exc: Exception) -> str:
    """``copy_error:<class>``, plus Box's HTTP status and error code when Box answered.

    Box's own code (``access_denied_insufficient_permissions``, say) is what tells a
    person what to fix; the message and any URL are never included.
    """
    reason = f"copy_error:{type(exc).__name__}"
    status = getattr(exc, "status", None)
    code = getattr(exc, "code", None)
    if isinstance(status, int):
        reason += f":{status}"
    if isinstance(code, str) and code:
        reason += f":{code[:80]}"
    return reason


class CopyRun:
    """One message's work; its collaborators are injectable for tests."""

    def __init__(
        self,
        *,
        rows: Rows,
        platform: Platform,
        settings: cfg.Settings,
        client: Any,
        s3: Any,
        bucket: str,
        send: Callable[[dict[str, Any], int], None],
        connector_id: str,
        remaining: Callable[[], float],
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        copier: Callable[..., Any] = copy_to_s3,
        send_report: Callable[[dict[str, Any], int], None] | None = None,
    ) -> None:
        self.rows = rows
        self.platform = platform
        self.settings = settings
        self.client = client
        self.s3 = s3
        self.bucket = bucket
        self.send = send
        self.connector_id = connector_id
        self.remaining = remaining
        self.now = now
        self.copier = copier
        self.send_report = send_report

    # ------------------------------------------------------------------ run

    def run(self, message: dict[str, Any]) -> str:
        """Do one message. Answers what happened (``done``, ``requeued``, ``failed``,
        ``gone``, ``released``, ``skipped``)."""
        file_id = str(message["fileId"])
        attempt = int(message.get("attempt") or 0)
        row = self.rows.file(file_id)
        if row is None:
            return "skipped"  # the connector was swept, or the row never existed
        if self.rows.closing(self.now()):
            return "skipped"  # the connector is being deleted: its copies are being aborted
        if not cleanup.covered(row, self.rows.watched()):
            return self._released(message, row, attempt)
        source = BoxByteSource(self.client)
        try:
            obj = source.describe(file_id)
        except (BoxNotFound, BoxGone):
            return self._gone(message, row)
        except (BoxSignInLost, NotSignedIn):
            return self._wait_for_sign_in(message)
        except Exception as exc:  # noqa: BLE001 — a failed try, below
            return self._failed_try(message, row, f"describe_failed:{type(exc).__name__}", attempt)
        if row.get("copied_version_id") == obj.version_id and row.get("status") == COPIED:
            self._settle(message, ok=True, size=0, key=str(row.get("key") or message["key"]))
            return "done"
        key = str(row.get("key") or message["key"])
        tags = build_source_copy_tags(
            SourceCopyTags(
                source_system=SOURCE_SYSTEM,
                connector_id=self.connector_id,
                file_id=file_id,
                version_id=obj.version_id,
                checksum=obj.checksum,
            )
        )
        ledger = DynamoCopyLedger(self.rows.table, self.rows.pk)
        try:
            result = self.copier(
                source,
                file_id,
                s3=self.s3,
                bucket=self.bucket,
                key=key,
                ledger=ledger,
                copy_id=_ledger_id(file_id, obj.version_id, attempt),
                remaining_seconds=self.remaining(),
                tags=tags,
                content_type=mimetypes.guess_type(obj.name)[0],
                parallelism=DEFAULT_PARALLELISM,
                deep_verify=self.settings.deep_verify,
                stop_margin_seconds=DEFAULT_STOP_MARGIN_SECONDS,
            )
        except (BoxNotFound, BoxGone):
            return self._gone(message, row)
        except (BoxSignInLost, NotSignedIn):
            return self._wait_for_sign_in(message)
        except SourceChanged:
            return self._failed_try(message, row, "source_changed", attempt)
        except Exception as exc:  # noqa: BLE001 — a failed try: bounded, then listed
            return self._failed_try(message, row, _copy_error_reason(exc), attempt)
        if result.status == STATUS_DONE:
            self._copied(message, row, obj, key)
            return "done"
        if result.status == STATUS_RUNNING:
            # Out of time, or a slice failed: the ledger keeps what is done.
            delay = 30 if result.reason.startswith("slice_error") else 0
            self.send({**message, "versionId": obj.version_id}, delay)
            return "requeued"
        return self._failed_try(message, row, result.reason or "copy_failed", attempt)

    # ------------------------------------------------------------- outcomes

    def _copied(self, message: dict[str, Any], row: dict[str, Any], obj: Any, key: str) -> None:
        file_id = str(message["fileId"])
        self.rows.update_file(
            file_id,
            {
                "status": COPIED,
                "copied_version_id": obj.version_id,
                "copied_sha1": obj.checksum.value if obj.checksum else "",
                "copied_at": now_iso(self.now()),
                "key": key,
                "size": obj.size,
            },
            removes=("error", "failed_version_id", "queued_version_id", "queued_at"),
        )
        self.rows.mark_facts(file_id, self.now())
        self._ask_for_report(file_id)
        self._settle(message, ok=True, size=obj.size, key=key, kind=str(message.get("kind") or ""))
        logger.info("Copied", extra={"file_id": file_id, "key": key, "bytes": obj.size})

    def _ask_for_report(self, file_id: str) -> None:
        """Ask the report function to look for the asset soon. The FACTS# marker and the
        scheduled check still report it if this message is lost or cannot be sent."""
        if self.send_report is None:
            return
        try:
            self.send_report({"fileId": file_id, "attempt": 0}, REPORT_FIRST_DELAY_SECONDS)
        except Exception as exc:  # noqa: BLE001 — the scheduled check reports it instead
            logger.warning(
                "Report not queued", extra={"file_id": file_id, "error_type": type(exc).__name__}
            )

    def _released(self, message: dict[str, Any], row: dict[str, Any], attempt: int) -> str:
        """No watched folder covers the file any more (its folder was unwatched): the copy is
        not made, an upload it had open is aborted, and the file is forgotten if it was
        never copied. Its asset, if any, stays."""
        file_id = str(message["fileId"])
        copy_id = _ledger_id(file_id, str(message.get("versionId") or ""), attempt)
        open_copy = self.rows.get(f"COPY#{copy_id}")
        if open_copy is not None and open_copy.get("status") == STATUS_RUNNING:
            outcome = cleanup.stop_copy(
                self.rows,
                self.s3,
                bucket=self.bucket,
                ledger_row=open_copy,
                reason=cleanup.UNWATCHED_REASON,
            )
            if outcome == "pending":
                self.send(message, SIGN_IN_WAIT_SECONDS)  # the upload is not gone yet: look again
                return "requeued"
            self.rows.delete(f"COPY#{copy_id}")
        cleanup.forget_queued(self.rows, file_id, row)
        if not message.get("retryKey"):
            self._settle(message, ok=True, size=0, key=str(row.get("key") or message["key"]))
        logger.info("Copy dropped: its folder is not watched", extra={"file_id": file_id})
        return "released"

    def _gone(self, message: dict[str, Any], row: dict[str, Any]) -> str:
        """The file left Box before it was copied: nothing to copy, nothing failed."""
        ctx = Ctx(
            rows=self.rows,
            client=self.client,
            settings=self.settings,
            send_copy=self.send,
            now=self.now,
            watched=self.rows.watched(),
        )
        files.mark_removed(ctx, str(message["fileId"]), row)
        self._settle(message, ok=True, size=0, key=str(row.get("key") or message["key"]))
        return "gone"

    def _wait_for_sign_in(self, message: dict[str, Any]) -> str:
        self.send(message, SIGN_IN_WAIT_SECONDS)
        logger.warning("Box sign-in lost; the copy waits", extra={"file_id": message["fileId"]})
        return "requeued"

    def _failed_try(
        self, message: dict[str, Any], row: dict[str, Any], reason: str, attempt: int
    ) -> str:
        file_id = str(message["fileId"])
        if attempt + 1 < MAX_ATTEMPTS:
            self.send({**message, "attempt": attempt + 1}, RETRY_DELAYS[attempt])
            logger.warning(
                "Copy failed; trying again", extra={"file_id": file_id, "reason": reason}
            )
            return "requeued"
        key = str(row.get("key") or message["key"])
        self.rows.update_file(
            file_id,
            {
                "status": FAILED,
                "failed_version_id": str(message.get("versionId") or row.get("version_id") or ""),
                "error": {"code": reason.split(":", 1)[0], "message": reason[:200]},
                "attempts": attempt + 1,
            },
        )
        self._settle(message, ok=False, size=0, key=key, reason=reason)
        logger.error("Copy failed for good", extra={"file_id": file_id, "reason": reason})
        return "failed"

    def _settle(
        self,
        message: dict[str, Any],
        *,
        ok: bool,
        size: int,
        key: str,
        kind: str = "",
        reason: str = "",
    ) -> None:
        """Count the end of a copy against the sync that queued it, and report it."""
        sync_id = message.get("syncId")
        if not sync_id:
            return
        retry_key = message.get("retryKey")
        try:
            if retry_key:
                # A retry reports its own key; the sync's totals were closed by its walk.
                if ok:
                    self.platform.report_sync(sync_id, status="running", succeeded=[retry_key])
                else:
                    self.platform.report_sync(
                        sync_id,
                        status="running",
                        failures=[{"key": retry_key, "reason": reason[:500] or "failed"}],
                    )
                return
            counters: dict[str, int] = {"outstanding": -1, "processed": 1}
            if ok:
                counters["bytes"] = size
                if kind == "update":
                    counters["updated"] = 1
                elif kind:
                    counters["created"] = 1
            else:
                counters["errors"] = 1
            syncjob.add(self.rows, str(sync_id), **counters)
            if not ok:
                row = self.rows.sync_job(str(sync_id)) or {}
                self.platform.report_sync(
                    str(sync_id),
                    status="running",
                    stats=syncjob.stats_of(row),
                    failures=[{"key": key, "reason": reason[:500] or "failed"}],
                )
            syncjob.try_finish(self.rows, self.platform, str(sync_id))
        except Exception as exc:  # noqa: BLE001 — the copy's own outcome is already recorded
            logger.warning(
                "Sync not updated",
                extra={"sync_id": sync_id, "error_type": type(exc).__name__},
            )


# ---------------------------------------------------------------------------- Lambda


def handler(event: Any, context: Any) -> dict[str, Any]:
    """The copy queue's batch (size one). A message that cannot be read is dropped; any other
    failure is raised, so SQS delivers the message again and, after three, to its DLQ."""
    import boto3
    from handler import make_client

    started = time.monotonic()
    budget = context.get_remaining_time_in_millis() / 1000
    platform = from_environment()
    settings = cfg.load_settings(os.environ.get("CONNECTOR_CONFIG"))
    rows = Rows(
        boto3.resource("dynamodb").Table(os.environ["CONNECTORS_TABLE"]),
        os.environ["CONNECTOR_STATE_PK"],
    )
    sqs = boto3.client("sqs")
    queue_url = os.environ["COPY_QUEUE_URL"]

    def send(message: dict[str, Any], delay: int) -> None:
        sqs.send_message(
            QueueUrl=queue_url,
            MessageBody=json.dumps(message, separators=(",", ":")),
            DelaySeconds=max(0, min(900, int(delay))),
        )

    report_url = os.environ.get("REPORT_QUEUE_URL", "")

    def send_report(message: dict[str, Any], delay: int) -> None:
        sqs.send_message(
            QueueUrl=report_url,
            MessageBody=json.dumps(message, separators=(",", ":")),
            DelaySeconds=max(0, min(900, int(delay))),
        )

    run = CopyRun(
        rows=rows,
        platform=platform,
        settings=settings,
        client=make_client(platform, settings),
        s3=boto3.client("s3"),
        bucket=os.environ["LANDING_BUCKET"],
        send=send,
        connector_id=os.environ["CONNECTOR_ID"],
        remaining=lambda: budget - (time.monotonic() - started),
        send_report=send_report if report_url else None,
    )
    outcomes: list[str] = []
    for record in event.get("Records", []):
        try:
            message = json.loads(record["body"])
            message["fileId"], message["versionId"], message["key"]  # noqa: B018 — shape check
        except (ValueError, KeyError, TypeError):
            logger.error("Copy message dropped: unreadable")
            continue
        outcomes.append(run.run(message))
    return {"outcomes": outcomes}
