"""The control worker of a copying connector for an object store.

Copies the objects of one bucket or container into the connector's own landing bucket (the
platform's ingest function registers each copy as an asset) and keeps the copy in step with
the store. Nothing is ever written to the store. This function decides what to copy and what
to report; the copy function (:mod:`.copy_run`) moves the bytes. The platform invokes this
worker with ``{"action": ...}``:

* ``tick``: every few minutes (Scheduler): continue a listing that went quiet, report the
  facts that wait for an asset, queue again a copy whose message was lost and start the
  scheduled full check when it is due. The tick never lists the store on its own except for
  that check, and the check starts only after a first copy has run once;
* ``sync``: ``POST /connectors/{id}/sync`` with ``mode`` ``count`` or ``copy``;
* ``sync_retry``: the failure list's retry: queue the named objects' copies again;
* ``list``: the next run of a listing that saved its place;
* ``check_setup``: the bounded, read-only check of the customer's side (:mod:`.setup_check`);
* ``setup_secret``: make a new key for the connector's key secret and answer it once
  (:mod:`.setup_secret`); the only answer that carries a secret, and it is never logged;
* ``cleanup``: sent before the connector is deleted, and again until the answer is ``done``;
* ``stats``: a read-only summary of the worker's rows for the connector's page;
* ``webhook_pause`` and ``webhook_resume``: the connector was paused or resumed. While
  paused, hints are dropped; a resume starts one full check, because deliveries sent while
  paused were refused;
* ``asset_update_retry``: queue the given-up facts reports again.

Events arrive as hints on the hooks queue (:mod:`.hints`).

Every answer is ``{"ok": true, "result": {...}}`` or ``{"ok": false, "error": {"status",
"code", "message"}}``; nothing is raised to Lambda, so an asynchronous action is never
retried behind the next tick's back and a synchronous caller always gets a status to pass
through. Nothing secret reaches a log, and no answer carries one except ``setup_secret``'s
(the new key, shown once to the person who asked).
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from shared_utilities.sqs_send import send_message

from . import cleanup, hints, listing, report_run, setup_check, setup_secret, syncjob
from . import stats as stats_view
from .decide import COPYING, IGNORED
from .errors import ObjectGone, SignInLost, WorkerError, invalid, worker_error
from .objects import Ctx, consider, requeue_stale
from .platform_api import Platform, from_environment
from .settings import DAILY, OFF, WEEKLY, ConfigError, Settings
from .state import Rows, now_iso, parse_time
from .store import ObjectStore

logger = logging.getLogger(__name__)

ACTIONS = (
    "tick",
    "sync",
    "sync_retry",
    "list",
    "check_setup",
    "setup_secret",
    "cleanup",
    "stats",
    "webhook_pause",
    "webhook_resume",
    "asset_update_retry",
)
#: The actions that write state or start work: refused while the connector is being deleted.
#: ``setup_secret`` is one: it writes the key secret, which the delete is about to remove, and
#: it is the only one that also runs on a connector still waiting for its setup (it reads no
#: rows but the closing mark, which a connector that never ran does not have).
_WORKING_ACTIONS = frozenset(
    {"tick", "sync", "sync_retry", "list", "asset_update_retry", "setup_secret"}
)
#: What one ``cleanup`` call may take, so the connectors API's request can answer in time.
CLEANUP_MAX_BUDGET_SECONDS = 25.0
#: The tick's lock, so two ticks never work the same rows.
TICK_LOCK_SECONDS = 600
#: A listing whose row has not moved for this long lost its run: the tick starts another.
LISTING_STALLED_AFTER = timedelta(minutes=20)
_FULL_CHECK_EVERY = {DAILY: timedelta(days=1), WEEKLY: timedelta(days=7)}


class Worker:
    """One connector's control worker; its collaborators are injectable for tests."""

    def __init__(
        self,
        *,
        table: Any,
        pk: str,
        load_settings: Callable[[], Settings],
        make_store: Callable[[Platform, Settings], ObjectStore],
        parse_hint: hints.ParseHint,
        platform: Platform,
        lambda_client: Any = None,
        function_name: str | None = None,
        sqs_client: Any = None,
        s3_client: Any = None,
        secrets_client: Any = None,
        key_secret_arn: str | None = None,
        landing_bucket: str | None = None,
        copy_queue_url: str | None = None,
        report_queue_url: str | None = None,
        now: Callable[[], datetime] | None = None,
        remaining: Callable[[], float] | None = None,
    ) -> None:
        self.rows = Rows(table, pk)
        self._load_settings = load_settings
        self._make_store = make_store
        self._parse_hint = parse_hint
        self.platform = platform
        self.connector_id = str(getattr(platform, "connector_id", "") or "")
        self._lambda = lambda_client
        self.function_name = function_name
        self._sqs = sqs_client
        self._s3 = s3_client
        self._secrets = secrets_client
        self._key_secret_arn = key_secret_arn
        self.landing_bucket = landing_bucket or os.environ.get("LANDING_BUCKET", "")
        self.copy_queue_url = copy_queue_url or os.environ.get("COPY_QUEUE_URL", "")
        self.report_queue_url = report_queue_url or os.environ.get("REPORT_QUEUE_URL", "")
        self._now = now or (lambda: datetime.now(UTC))
        self.remaining = remaining or (lambda: 900.0)
        self._store: ObjectStore | None = None
        self._stats_cache: dict[str, tuple[float, dict[str, Any]]] = {}

    # ------------------------------------------------------------ plumbing

    def settings(self) -> Settings:
        try:
            return self._load_settings()
        except ConfigError as exc:
            raise WorkerError(500, "CONNECTOR_MISCONFIGURED", str(exc)) from None

    def now(self) -> datetime:
        return self._now()

    def store(self, settings: Settings) -> ObjectStore:
        """One store per container: its sign-in token outlives one call."""
        if self._store is None:
            self._store = self._make_store(self.platform, settings)
        return self._store

    def _send(self, url: str, message: dict[str, Any], delay: int) -> None:
        if self._sqs is None:
            import boto3

            self._sqs = boto3.client("sqs")
        send_message(
            url,
            json.dumps(message, separators=(",", ":")),
            tenant_id=str(getattr(self.platform, "tenant_id", "") or ""),
            delay_seconds=max(0, min(900, int(delay))),
            client=self._sqs,
        )

    def _send_copy(self, message: dict[str, Any], delay: int = 0) -> None:
        self._send(self.copy_queue_url, message, delay)

    def _send_report(self, message: dict[str, Any], delay: int = 0) -> None:
        self._send(self.report_queue_url, message, delay)

    def s3(self) -> Any:
        if self._s3 is None:
            import boto3

            self._s3 = boto3.client("s3")
        return self._s3

    def secrets(self) -> Any:
        if self._secrets is None:
            import boto3

            self._secrets = boto3.client("secretsmanager")
        return self._secrets

    def ctx(self, settings: Settings) -> Ctx:
        return Ctx(
            rows=self.rows,
            store=self.store(settings),
            settings=settings,
            send_copy=self._send_copy,
            send_report=self._send_report if self.report_queue_url else None,
            connector_id=self.connector_id,
            now=self._now,
        )

    def _invoke_self(self, payload: dict[str, Any]) -> None:
        if self._lambda is None:
            import boto3

            self._lambda = boto3.client("lambda")
        self._lambda.invoke(
            FunctionName=self.function_name,
            InvocationType="Event",
            Payload=json.dumps(payload).encode(),
        )

    def _continue_listing(self, job_id: str) -> None:
        self._invoke_self({"action": "list", "jobId": job_id})

    def _start_listing(self, ctx: Ctx, mode: str, kind: str) -> str:
        """Save a listing and have a fresh run of this function take it (the caller's run
        keeps its own time for what it is doing)."""
        job_id = listing.start_job(ctx, mode, kind)
        self._continue_listing(job_id)
        return job_id

    def _run_listing(self, ctx: Ctx, job_id: str) -> dict[str, Any]:
        return listing.run_job(ctx, self.platform, job_id, self.remaining, self._continue_listing)

    # ------------------------------------------------------------- dispatch

    def dispatch(self, event: dict[str, Any]) -> dict[str, Any]:
        action = event.get("action")
        if action not in ACTIONS:
            raise WorkerError(400, "UNKNOWN_ACTION", f"unknown action {action!r}")
        settings = self.settings()
        if action in _WORKING_ACTIONS and self.rows.closing(self._now()):
            raise WorkerError(409, "CONNECTOR_CLOSING", "The connector is being deleted")
        try:
            return getattr(self, f"_do_{action}")(event, settings)
        except WorkerError:
            raise
        except Exception as exc:
            raise worker_error(exc) from None

    def handle_hints(self, event: dict[str, Any]) -> dict[str, Any]:
        return hints.handle_batch(self, event, self._parse_hint)

    # -------------------------------------------------------------- actions

    def _do_stats(self, event: dict[str, Any], settings: Settings) -> dict[str, Any]:
        return stats_view.collect(
            self.rows,
            settings,
            now=self._now(),
            monotonic=time.monotonic(),
            cache=self._stats_cache,
        )

    def _do_check_setup(self, event: dict[str, Any], settings: Settings) -> dict[str, Any]:
        return setup_check.run(self.store(settings), self.rows)

    def _do_setup_secret(self, event: dict[str, Any], settings: Settings) -> dict[str, Any]:
        return setup_secret.run(
            arn=self._key_secret_arn
            if self._key_secret_arn is not None
            else os.environ.get(setup_secret.KEY_SECRET_ARN_VARIABLE, ""),
            name=event.get("name"),
            secrets=self.secrets,
            now=self._now,
        )

    def _do_asset_update_retry(self, event: dict[str, Any], settings: Settings) -> dict[str, Any]:
        return report_run.retry_given_up(self.ctx(settings))

    def _do_webhook_pause(self, event: dict[str, Any], settings: Settings) -> dict[str, Any]:
        self.rows.update_stream({"paused": True})
        return {"paused": True}

    def _do_webhook_resume(self, event: dict[str, Any], settings: Settings) -> dict[str, Any]:
        sets: dict[str, Any] = {"paused": False}
        if (self.rows.stream() or {}).get("first_copy_at"):
            sets["relist_due"] = True  # deliveries sent while paused were refused
        self.rows.update_stream(sets)
        return {"paused": False}

    def _do_cleanup(self, event: dict[str, Any], settings: Settings) -> dict[str, Any]:
        try:
            asked = float(event.get("budgetSeconds") or CLEANUP_MAX_BUDGET_SECONDS)
        except (TypeError, ValueError):
            raise invalid("budgetSeconds must be a number") from None
        budget = max(1.0, min(asked, CLEANUP_MAX_BUDGET_SECONDS, self.remaining() - 5.0))
        return cleanup.run(
            self.rows,
            self.s3(),
            bucket=self.landing_bucket,
            now=self._now,
            budget_seconds=budget,
        )

    def _do_list(self, event: dict[str, Any], settings: Settings) -> dict[str, Any]:
        job_id = event.get("jobId")
        if not isinstance(job_id, str) or not job_id:
            raise invalid("jobId is required")
        return self._run_listing(self.ctx(settings), job_id)

    # ------------------------------------------------------------------ sync

    def _do_sync(self, event: dict[str, Any], settings: Settings) -> dict[str, Any]:
        """``POST /connectors/{id}/sync``: list the bucket and count (``count``) or queue what
        the catalog lacks (``copy``), reporting through the sync report route."""
        sync_id = _sync_id(event)
        mode = event.get("mode") or listing.MODE_COPY
        if mode not in (listing.MODE_COUNT, listing.MODE_COPY):
            raise invalid("mode must be count or copy")
        ctx = self.ctx(settings)
        syncjob.create(self.rows, sync_id, str(mode), None, self._now())
        job_id = listing.start_job(ctx, str(mode), listing.KIND_SYNC, sync_id=sync_id)
        try:
            return {"syncId": sync_id, "mode": mode, **self._run_listing(ctx, job_id)}
        except Exception as exc:
            error = worker_error(exc)
            self.platform.report_sync(
                sync_id, status="failed", message=f"{error.code}: {error.message}"[:500]
            )
            raise

    def _do_sync_retry(self, event: dict[str, Any], settings: Settings) -> dict[str, Any]:
        """The failure list's retry: queue the named objects' copies again."""
        sync_id = _sync_id(event)
        keys = event.get("keys")
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
            raise invalid("keys must be a list of keys")
        ctx = self.ctx(settings)
        queued = 0
        failures: list[dict[str, str]] = []
        for key in keys[:1000]:
            reason = self._retry_one(ctx, sync_id, key)
            if reason is None:
                queued += 1
            else:
                failures.append({"key": key, "reason": reason})
        if failures:
            self.platform.report_sync(sync_id, status="running", failures=failures)
        return {"syncId": sync_id, "queued": queued, "failed": len(failures)}

    def _retry_one(self, ctx: Ctx, sync_id: str, key: str) -> str | None:
        try:
            facts = ctx.store.describe(key)
        except SignInLost:
            raise
        except ObjectGone:
            facts = None
        except Exception as exc:
            return worker_error(exc).message
        if facts is None:
            consider(ctx, key, None)
            return "The object is not in the bucket any more"
        decision = consider(ctx, key, facts, force=True, sync_id=sync_id, retry_key=key)
        if decision.action in COPYING:
            return None
        if decision.action == IGNORED:
            return "The object does not pass the include and exclude patterns"
        return "The object did not need copying"

    # ------------------------------------------------------------------ tick

    def _lock(self) -> bool:
        from botocore.exceptions import ClientError

        now = self._now()
        until = now + timedelta(seconds=TICK_LOCK_SECONDS)
        try:
            self.rows.update_stream(
                {"lock_until": now_iso(until)},
                condition="attribute_not_exists(#l) OR #l < :now",
                condition_names={"#l": "lock_until"},
                condition_values={":now": now_iso(now)},
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def _unlock(self) -> None:
        self.rows.update_stream({}, removes=("lock_until",))

    def _do_tick(self, event: dict[str, Any], settings: Settings) -> dict[str, Any]:
        return self.tick(settings)

    def tick(self, settings: Settings) -> dict[str, Any]:
        """The scheduled run: housekeeping only. A failure is logged and the next tick tries
        again; the platform's health reads the worker's alarm, not this answer."""
        if not self._lock():
            return {"skipped": "another tick is running"}
        ctx = self.ctx(settings)
        result: dict[str, Any] = {}
        try:
            result["listings"] = self._keep_listings_going()
            result["scheduled"] = self._scheduled_check(ctx)
            result["stale"] = requeue_stale(ctx)
            result["facts"] = report_run.report_pending(ctx, self.platform)
        except Exception as exc:
            error = worker_error(exc)
            result["error"] = error.as_error()
            logger.warning(
                "Tick failed", extra={"code": error.code, "error_type": type(exc).__name__}
            )
        finally:
            self._unlock()
        return result

    def _keep_listings_going(self) -> dict[str, int]:
        """Start another run of a listing that went quiet (its run was lost)."""
        resumed = 0
        now = self._now()
        for job in self.rows.listings():
            updated = parse_time(job.get("updated_at"))
            if updated is None or now - updated >= LISTING_STALLED_AFTER:
                self.rows.save_listing(str(job["job_id"]), {"updated_at": now_iso(now)})
                self._continue_listing(str(job["job_id"]))
                resumed += 1
        return {"resumed": resumed}

    def _scheduled_check(self, ctx: Ctx) -> bool:
        """The full check (a ``copy`` listing). Never before a first copy has run once, and
        never while a listing is under way or the connector is paused."""
        every = _FULL_CHECK_EVERY.get(ctx.settings.full_sync_schedule)
        stream = self.rows.stream() or {}
        if ctx.settings.full_sync_schedule == OFF and not stream.get("relist_due"):
            return False
        if not stream.get("first_copy_at") or stream.get("paused") or self.rows.listings():
            return False
        last = parse_time(stream.get("last_full_check_at"))
        due = bool(stream.get("relist_due")) or (
            every is not None and (last is None or self._now() - last >= every)
        )
        if not due:
            return False
        kind = listing.KIND_RESUME if stream.get("relist_due") else listing.KIND_SCHEDULED
        self._start_listing(ctx, listing.MODE_COPY, kind)
        return True


def _sync_id(event: dict[str, Any]) -> str:
    sync_id = event.get("syncId")
    if not isinstance(sync_id, str) or not sync_id:
        raise invalid("syncId is required")
    return sync_id


# ---------------------------------------------------------------------------- Lambda


class ControlLambda:
    """The control function's entry point: one worker per container, built on first use."""

    def __init__(
        self,
        *,
        load_settings: Callable[[Any], Settings],
        make_store: Callable[[Platform, Settings], ObjectStore],
        parse_hint: hints.ParseHint,
    ) -> None:
        self._load_settings = load_settings
        self._make_store = make_store
        self._parse_hint = parse_hint
        self._worker: Worker | None = None

    def worker(self, context: Any) -> Worker:
        import boto3

        if self._worker is None:
            raw = os.environ.get("CONNECTOR_CONFIG")
            self._worker = Worker(
                table=boto3.resource("dynamodb").Table(os.environ["CONNECTORS_TABLE"]),
                pk=os.environ["CONNECTOR_STATE_PK"],
                load_settings=lambda: self._load_settings(raw),
                make_store=self._make_store,
                parse_hint=self._parse_hint,
                platform=from_environment(),
                function_name=(
                    getattr(context, "invoked_function_arn", None)
                    or os.environ.get("AWS_LAMBDA_FUNCTION_NAME")
                ),
            )
        remaining = getattr(context, "get_remaining_time_in_millis", None)
        if callable(remaining):
            started = time.monotonic()
            budget = remaining() / 1000
            self._worker.remaining = lambda: budget - (time.monotonic() - started)
        return self._worker

    def __call__(self, event: Any, context: Any) -> dict[str, Any]:
        worker = self.worker(context)
        if hints.is_sqs_event(event):
            return worker.handle_hints(event)
        action = event.get("action") if isinstance(event, dict) else None
        result = answer(worker, event)
        logger.info(
            "Worker action finished",
            extra={
                "action": action,
                "ok": result["ok"],
                **({"code": result["error"]["code"]} if not result["ok"] else {}),
            },
        )
        return result


def answer(worker: Worker, event: Any) -> dict[str, Any]:
    try:
        if not isinstance(event, dict):
            raise invalid("the payload must be an object")
        return {"ok": True, "result": worker.dispatch(event)}
    except WorkerError as exc:
        return {"ok": False, "error": exc.as_error()}
    except Exception as exc:
        logger.error("Worker action failed", extra=_failure_facts(event, exc))
        return {"ok": False, "error": worker_error(exc).as_error()}


def _failure_facts(event: Any, exc: BaseException) -> dict[str, str]:
    """What a failed action's log line says: the action, the error's class and, for an AWS
    or store refusal, its code. Never the message (it can carry a URL) and never a stack."""
    facts = {
        "action": str(event.get("action") or "") if isinstance(event, dict) else "",
        "error_type": type(exc).__name__,
    }
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        facts["error_code"] = str((response.get("Error") or {}).get("Code") or "")
    elif isinstance(getattr(exc, "code", None), str):
        facts["error_code"] = str(exc.code)
    return facts
