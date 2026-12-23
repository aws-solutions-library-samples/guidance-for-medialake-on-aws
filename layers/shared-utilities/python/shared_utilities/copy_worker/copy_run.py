"""The copy function: one object per queue message.

A message is ``{"fileId", "name", "versionId", "key", "kind", "attempt", "syncId"?,
"retryKey"?}``. The function copies the object's current version to ``key`` (the object's
own name) in the connector's landing bucket with the shared copy engine
(:mod:`shared_utilities.remote_copy`):

* a copy is one multipart upload in slices, several at once, its state in a ``COPY#`` ledger
  row, so a run that dies loses only its open slices;
* a run stops at 25 of its 30 minutes and queues the same message again; the next run (here
  or beside it) takes up the ledger;
* the sizes are always checked, and the whole object's checksum against the store's
  (CRC32C at any size, SHA-1 and MD5 under 5 GiB or with ``deepVerify``);
* the object is stored with the copy tags (``contracts/source-copy-tags``): the S3
  connector's worker forwards them when it registers the asset, which is how the Assets
  service knows this connector may report facts for it. ``file-id`` is the SHA-256 of the
  object's name;
* an object that changed while it was copied is dropped and judged again: the newer
  version's copy follows. An object that is gone makes no asset;
* a copy that fails is tried again later (three tries, growing waits), then left listed as
  failed with its reason. A lost sign-in is not the object's failure: the message waits.

Bytes and tokens are never logged; the logs name the key and the outcome.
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

from shared_utilities.remote_copy import DynamoCopyLedger, SourceChanged, copy_to_s3
from shared_utilities.remote_copy.runner import (
    DEFAULT_PARALLELISM,
    DEFAULT_STOP_MARGIN_SECONDS,
    STATUS_DONE,
    STATUS_RUNNING,
)
from shared_utilities.source_copy_tags import SourceCopyTags, build_source_copy_tags
from shared_utilities.sqs_send import send_message

from . import syncjob
from .errors import ObjectGone, SignInLost
from .objects import Ctx, consider, mark_removed, request_report
from .platform_api import Platform
from .settings import Settings
from .state import COPIED, FAILED, Rows, file_id_of, now_iso
from .store import ObjectStore, StoreByteSource

logger = logging.getLogger(__name__)

#: How many times an object is tried before it is left failed.
MAX_ATTEMPTS = 3
#: Waits before the next try, by the number of failures so far (seconds; SQS caps at 900).
RETRY_DELAYS = (60, 300, 900)
#: How long a message waits while the sign-in is lost.
SIGN_IN_WAIT_SECONDS = 300
#: How long after a copy lands the report function first looks for its asset (seconds).
REPORT_FIRST_DELAY_SECONDS = 15


def ledger_id(file_id: str, version_id: str, attempt: int) -> str:
    """One ledger row per object version, and a fresh one for each retry (a failed copy's
    row is final)."""
    base = f"{file_id}-{version_id}"
    return f"{base}-r{attempt}" if attempt else base


def copy_error_reason(exc: Exception) -> str:
    """``copy_error:<class>``, plus the store's HTTP status and code when it answered. The
    message and any URL are never included."""
    reason = f"copy_error:{type(exc).__name__}"
    status = getattr(exc, "status", None)
    code = getattr(exc, "code", None)
    if isinstance(status, int) and status:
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
        settings: Settings,
        store: ObjectStore,
        s3: Any,
        bucket: str,
        send: Callable[[dict[str, Any], int], None],
        connector_id: str,
        source_system: str,
        remaining: Callable[[], float],
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        copier: Callable[..., Any] = copy_to_s3,
        send_report: Callable[[dict[str, Any], int], None] | None = None,
    ) -> None:
        self.rows = rows
        self.platform = platform
        self.settings = settings
        self.store = store
        self.s3 = s3
        self.bucket = bucket
        self.send = send
        self.connector_id = connector_id
        self.source_system = source_system
        self.remaining = remaining
        self.now = now
        self.copier = copier
        self.send_report = send_report

    def _ctx(self) -> Ctx:
        return Ctx(
            rows=self.rows,
            store=self.store,
            settings=self.settings,
            send_copy=self.send,
            send_report=self.send_report,
            connector_id=self.connector_id,
            now=self.now,
        )

    # ------------------------------------------------------------------ run

    def run(self, message: dict[str, Any]) -> str:
        """Do one message. Answers what happened (``done``, ``requeued``, ``failed``,
        ``gone``, ``changed``, ``skipped``)."""
        name = str(message["name"])
        file_id = str(message["fileId"])
        attempt = int(message.get("attempt") or 0)
        if file_id_of(name) != file_id or str(message.get("key") or name) != name:
            return "skipped"  # not a message this connector wrote
        row = self.rows.file(file_id)
        if row is None:
            return "skipped"  # the connector was swept, or the row never existed
        if self.rows.closing(self.now()):
            return "skipped"  # the connector is being deleted: its copies are being aborted
        try:
            facts = self.store.describe(name)
        except SignInLost:
            return self._wait_for_sign_in(message)
        except Exception as exc:
            return self._failed_try(message, row, f"describe_failed:{type(exc).__name__}", attempt)
        if facts is None:
            return self._gone(message, row)
        if facts.skip_reason and row.get("copied_version_id") != facts.version:
            # The store now says this version cannot be copied: record that, copy nothing.
            return self._changed(message, name)
        if row.get("copied_version_id") == facts.version and row.get("status") == COPIED:
            self._settle(message, ok=True, size=0, key=name)
            return "done"
        tags = build_source_copy_tags(
            SourceCopyTags(
                source_system=self.source_system,
                connector_id=self.connector_id,
                file_id=file_id,
                version_id=facts.version,
                checksum=facts.checksum,
            )
        )
        ledger = DynamoCopyLedger(self.rows.table, self.rows.pk)
        source = StoreByteSource(self.store)
        try:
            source.describe(name)  # pins this version for the engine's reads
            result = self.copier(
                source,
                name,
                s3=self.s3,
                bucket=self.bucket,
                key=name,
                ledger=ledger,
                copy_id=ledger_id(file_id, facts.version, attempt),
                remaining_seconds=self.remaining(),
                tags=tags,
                content_type=_content_type(facts.content_type, name),
                parallelism=DEFAULT_PARALLELISM,
                deep_verify=self.settings.deep_verify,
                stop_margin_seconds=DEFAULT_STOP_MARGIN_SECONDS,
            )
        except ObjectGone:
            return self._gone(message, row)
        except SignInLost:
            return self._wait_for_sign_in(message)
        except SourceChanged:
            return self._changed(message, name)
        except Exception as exc:
            return self._failed_try(message, row, copy_error_reason(exc), attempt)
        if result.status == STATUS_DONE:
            overtaken = self._overtaken(file_id, row, facts)
            self._copied(message, facts)
            if overtaken:
                self._judge_again(name)
            return "done"
        if result.status == STATUS_RUNNING:
            # Out of time, or a slice failed: the ledger keeps what is done.
            delay = 30 if result.reason.startswith("slice_error") else 0
            self.send({**message, "versionId": facts.version}, delay)
            return "requeued"
        if result.reason == "source_changed":
            return self._changed(message, name)
        return self._failed_try(message, row, result.reason or "copy_failed", attempt)

    # ------------------------------------------------------------- outcomes

    def _copied(self, message: dict[str, Any], facts: Any) -> None:
        file_id = str(message["fileId"])
        self.rows.update_file(
            file_id,
            {
                "status": COPIED,
                "copied_version_id": facts.version,
                "copied_checksum": facts.checksum.encode() if facts.checksum else "",
                "copied_at": now_iso(self.now()),
                "key": facts.name,
                "size": facts.size,
                **({"modified_at": facts.modified} if facts.modified else {}),
            },
            removes=("error", "failed_version_id", "queued_version_id", "queued_at"),
        )
        self.rows.mark_facts(file_id, self.now())
        request_report(self._ctx(), file_id, REPORT_FIRST_DELAY_SECONDS)
        self._settle(
            message, ok=True, size=facts.size, key=facts.name, kind=str(message.get("kind") or "")
        )
        logger.info("Copied", extra={"key": facts.name, "bytes": facts.size})

    def _overtaken(self, file_id: str, row: dict[str, Any], facts: Any) -> bool:
        """Whether another version of the object was copied while this one was (E49). A
        store that keeps versions lets an old version be read to its end after a newer one
        exists (seen live: 400 MB, 2.6 s past the overwrite), so the old version's copy can
        land after the newer one's and end on top. ``row`` is the row as this run found it."""
        latest = self.rows.file(file_id) or {}
        other = latest.get("copied_version_id")
        return bool(other) and other != facts.version and other != row.get("copied_version_id")

    def _judge_again(self, name: str) -> None:
        """This copy overtook a newer one: look at the object again, so the version the
        store has now is copied last. A look that fails is left to the full check, which
        sees that the copied version is not the store's."""
        try:
            consider(self._ctx(), name, self.store.describe(name))
        except Exception as exc:
            logger.warning(
                "Overtaken copy not judged again",
                extra={"key": name, "error_type": type(exc).__name__},
            )
            return
        logger.info("Copy overtook a newer one: judged again", extra={"key": name})

    def _gone(self, message: dict[str, Any], row: dict[str, Any]) -> str:
        """The object left the store before it was copied: nothing to copy, nothing failed."""
        mark_removed(self._ctx(), str(message["name"]), row)
        self._settle(message, ok=True, size=0, key=str(message["name"]))
        return "gone"

    def _changed(self, message: dict[str, Any], name: str) -> str:
        """The object changed while it was copied: this copy is dropped and the object is
        judged again, so the newer version's copy (or its removal) follows."""
        try:
            consider(self._ctx(), name, self.store.describe(name))
        except SignInLost:
            return self._wait_for_sign_in(message)
        self._settle(message, ok=True, size=0, key=name)
        logger.info("Copy dropped: the object changed", extra={"key": name})
        return "changed"

    def _wait_for_sign_in(self, message: dict[str, Any]) -> str:
        self.send(message, SIGN_IN_WAIT_SECONDS)
        logger.warning("Sign-in lost; the copy waits", extra={"key": message.get("name")})
        return "requeued"

    def _failed_try(
        self, message: dict[str, Any], row: dict[str, Any], reason: str, attempt: int
    ) -> str:
        file_id = str(message["fileId"])
        name = str(message["name"])
        if attempt + 1 < MAX_ATTEMPTS:
            self.send({**message, "attempt": attempt + 1}, RETRY_DELAYS[attempt])
            logger.warning("Copy failed; trying again", extra={"key": name, "reason": reason})
            return "requeued"
        self.rows.update_file(
            file_id,
            {
                "status": FAILED,
                "failed_version_id": str(message.get("versionId") or row.get("version_id") or ""),
                "error": {"code": reason.split(":", 1)[0], "message": reason[:200]},
                "attempts": attempt + 1,
            },
        )
        self._settle(message, ok=False, size=0, key=name, reason=reason)
        logger.error("Copy failed for good", extra={"key": name, "reason": reason})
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
                # A retry reports its own key; the sync's totals were closed by its listing.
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
                    failures=[{"key": key[:1024], "reason": reason[:500] or "failed"}],
                )
            syncjob.try_finish(self.rows, self.platform, str(sync_id))
        except Exception as exc:
            logger.warning(
                "Sync not updated",
                extra={"sync_id": sync_id, "error_type": type(exc).__name__},
            )


def _content_type(reported: str | None, name: str) -> str | None:
    """The store's content type unless it is the generic one; else a guess from the name."""
    if reported and reported != "application/octet-stream":
        return reported
    return mimetypes.guess_type(name)[0] or reported


# ---------------------------------------------------------------------------- Lambda


def handle_queue_event(
    event: Any,
    context: Any,
    *,
    settings: Settings,
    make_store: Callable[[Platform, Settings], ObjectStore],
    source_system: str,
    platform: Platform | None = None,
) -> dict[str, Any]:
    """The copy queue's batch (size one). A message that cannot be read is dropped; any
    other failure is raised, so SQS delivers the message again and, after three, to its DLQ.
    ``make_store`` builds the provider's store for one invocation."""
    import boto3

    from .platform_api import from_environment

    started = time.monotonic()
    budget = context.get_remaining_time_in_millis() / 1000
    platform = platform or from_environment()
    rows = Rows(
        boto3.resource("dynamodb").Table(os.environ["CONNECTORS_TABLE"]),
        os.environ["CONNECTOR_STATE_PK"],
    )
    sqs = boto3.client("sqs")

    def sender(env_name: str) -> Callable[[dict[str, Any], int], None]:
        def send(message: dict[str, Any], delay: int) -> None:
            send_message(
                os.environ[env_name],
                json.dumps(message, separators=(",", ":")),
                tenant_id=platform.tenant_id,
                delay_seconds=max(0, min(900, int(delay))),
                client=sqs,
            )

        return send

    run = CopyRun(
        rows=rows,
        platform=platform,
        settings=settings,
        store=make_store(platform, settings),
        s3=boto3.client("s3"),
        bucket=os.environ["LANDING_BUCKET"],
        send=sender("COPY_QUEUE_URL"),
        connector_id=os.environ["CONNECTOR_ID"],
        source_system=source_system,
        remaining=lambda: budget - (time.monotonic() - started),
        send_report=sender("REPORT_QUEUE_URL") if os.environ.get("REPORT_QUEUE_URL") else None,
    )
    outcomes: list[str] = []
    for record in event.get("Records", []):
        try:
            message = json.loads(record["body"])
            message["fileId"], message["name"], message["versionId"]
        except (ValueError, KeyError, TypeError):
            logger.error("Copy message dropped: unreadable")
            continue
        outcomes.append(run.run(message))
    return {"outcomes": outcomes}
