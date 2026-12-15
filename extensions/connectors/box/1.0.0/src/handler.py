"""Box connector 1.0.0: the control worker.

Copies the files of chosen Box folders into a bucket an S3 connector watches, and keeps the
copy in step with Box. Nothing is ever written to Box. This function decides what to copy
and what to report; the copy function (:mod:`copy_handler`) moves the bytes. The platform
invokes this worker with ``{"action": ...}``:

* ``tick``: every ``pollIntervalMinutes`` (Scheduler): read Box's change list from the saved
  position (:mod:`changes`), start the first walk of any folder that has none, continue a
  walk that went quiet, start the scheduled full sync when it is due and report the facts
  that are waiting for an asset (:mod:`facts`). It stamps every watched folder as observed,
  so a quiet folder never reads as stalled;
* ``observe``: sent by the connectors API when a folder is watched: take the change list's
  position, then walk the folder (:mod:`walker`);
* ``release``: sent when a folder is unwatched: its assets stay; copies of files only that
  folder covered stop (:mod:`cleanup`); a new watch walks it again;
* ``cleanup``: sent by the connectors API before the connector is deleted, and again until the
  answer is ``done``: stop all work, abort open uploads, remove the connector's rows
  (:mod:`cleanup`);
* ``walk``: the next run of a walk that saved its place;
* ``sync`` and ``sync_retry``: ``POST /connectors/{id}/sync``: walk the watched folders (or
  one) and queue the copies, reporting through the sync report route;
* ``stats``: a read-only summary of the connector's rows for its page (:mod:`stats`);
* ``webhook_activate``, ``webhook_deactivate``, ``webhook_pause``, ``webhook_resume``: webhook
  mode, asked by the connectors service (:mod:`box_webhooks`): the worker subscribes to
  Box (one webhook per watched folder, never the root) or removes the webhooks. In webhook
  mode the hooks queue feeds this function too (:mod:`hooks`) and the tick is the safety
  check: it reads the change list and repairs the webhooks;
* ``list_available_sources``: the folders inside one folder (the picker, a tree through
  ``parent``); ``check_watchable``: whether a folder may be watched and where it sits.

Every answer is ``{"ok": true, "result": {...}}`` or ``{"ok": false, "error": {"status",
"code", "message"}}``; nothing is raised to Lambda, so an asynchronous action is never
retried behind the next tick's back and a synchronous caller always gets a status to pass
through. Nothing secret reaches a log or an answer: the token lives in memory only.
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import box_webhooks
import catalog
import changes
import cleanup
import config as cfg
import facts
import files
import scope
import stats as stats_view
import syncjob
import walker
from box_api import ITEM_FIELDS, BoxClient
from box_errors import (
    BoxBadRequest,
    BoxError,
    BoxGone,
    BoxNoAccess,
    BoxNotFound,
    BoxRateLimited,
    BoxServerError,
    BoxSignInLost,
)
from context import Ctx
from errors import WorkerError, invalid
from platform_api import NotSignedIn, Platform, PlatformError, from_environment
from state import Rows, now_iso

try:  # Lambda Powertools is a layer; tests may not have it on the path.
    from aws_lambda_powertools import Logger

    logger = Logger(service="box-connector")
except ImportError:  # pragma: no cover
    logger = logging.getLogger(__name__)

ACTIONS = (
    "tick",
    "observe",
    "release",
    "cleanup",
    "walk",
    "sync",
    "sync_retry",
    "list_available_sources",
    "check_watchable",
    "stats",
    "asset_update_retry",
    "webhook_activate",
    "webhook_deactivate",
    "webhook_pause",
    "webhook_resume",
)
#: The actions that write state or start work: refused while the connector is being deleted.
_WORKING_ACTIONS = frozenset(
    {
        "tick",
        "observe",
        "walk",
        "sync",
        "sync_retry",
        "asset_update_retry",
        "webhook_activate",
        "webhook_resume",
    }
)
#: What a synchronous ``webhook_activate`` may spend (the platform waits 70 s for it), and
#: what ``webhook_deactivate`` may.
ACTIVATE_BUDGET_SECONDS = 45.0
DEACTIVATE_BUDGET_SECONDS = 50.0
#: What one ``cleanup`` call may take, so the connectors API's request can answer in time.
CLEANUP_MAX_BUDGET_SECONDS = 25.0
_FOLDER_ID = "0123456789"
#: The tick's lock on the change list, so two ticks never read the same position.
TICK_LOCK_SECONDS = 600
#: A walk whose row has not moved for this long lost its run: the tick starts another.
WALK_STALLED_AFTER = timedelta(minutes=20)
_FULL_SYNC_EVERY = {cfg.DAILY: timedelta(days=1), cfg.WEEKLY: timedelta(days=7)}


def _environment_hooks() -> dict[str, str]:
    """The webhook-mode variables the platform sets on the worker while the subscription
    exists (and removes when it ends)."""
    return {name: os.environ.get(name, "") for name in ("HOOKS_QUEUE_URL", "WEBHOOK_ENDPOINT_URL")}


def box_error(exc: BaseException) -> WorkerError:
    """A Box (or credential) failure as the worker's error, without URLs or tokens."""
    if isinstance(exc, WorkerError):
        return exc
    if isinstance(exc, (BoxSignInLost, NotSignedIn)):
        return WorkerError(409, "BOX_SIGN_IN_LOST", "The Box sign-in was lost; reconnect Box")
    if isinstance(exc, PlatformError):
        return WorkerError(502, "INTEGRATION_UNAVAILABLE", str(exc))
    if isinstance(exc, BoxRateLimited):
        return WorkerError(429, "BOX_RATE_LIMITED", "Box is limiting requests")
    if isinstance(exc, BoxNotFound):
        return WorkerError(404, "BOX_NOT_FOUND", "Box has no such item")
    if isinstance(exc, BoxNoAccess):
        return WorkerError(403, "BOX_NO_ACCESS", "The Box user may not read this")
    if isinstance(exc, BoxGone):
        return WorkerError(410, "BOX_GONE", "The Box item is gone")
    if isinstance(exc, BoxBadRequest):
        return WorkerError(400, "BOX_REFUSED", "Box refused the request")
    if isinstance(exc, (BoxServerError, BoxError)):
        return WorkerError(502, "BOX_UNAVAILABLE", "Box did not answer")
    return WorkerError(500, "INTERNAL_ERROR", "the connector worker failed")


_CLIENTS: dict[tuple[str, int], BoxClient] = {}


def make_client(platform: Platform, settings: cfg.Settings) -> BoxClient:
    """One client per integration and call limit, kept for the container's life (its rate
    limiter must outlive one call). The limit is this container's share of the connector's
    total (:attr:`config.Settings.calls_per_container`)."""
    key = (settings.integration_id, settings.calls_per_container)
    client = _CLIENTS.get(key)
    if client is None:
        integration = settings.integration_id
        client = BoxClient(
            lambda: platform.box_token(integration),
            lambda: platform.forget_token(integration),
            calls_per_minute=settings.calls_per_container,
        )
        _CLIENTS[key] = client
    return client


class Worker:
    """One connector's worker; its collaborators are injectable for tests."""

    def __init__(
        self,
        *,
        table: Any,
        pk: str,
        connector_config: str | None,
        platform: Platform,
        lambda_client: Any = None,
        function_name: str | None = None,
        sqs_client: Any = None,
        s3_client: Any = None,
        target_bucket: str | None = None,
        copy_queue_url: str | None = None,
        report_queue_url: str | None = None,
        client_factory: Callable[[Platform, cfg.Settings], Any] = make_client,
        now: Callable[[], datetime] | None = None,
        remaining: Callable[[], float] | None = None,
        hooks_env: Callable[[], dict[str, str]] | None = None,
        gate: Callable[[str], tuple[int, Any]] = box_webhooks.anonymous_gate,
    ) -> None:
        self.rows = Rows(table, pk)
        self.connector_config = connector_config
        self.platform = platform
        self.connector_id = str(getattr(platform, "connector_id", "") or "")
        self._lambda = lambda_client
        self.function_name = function_name
        self._sqs = sqs_client
        self._s3 = s3_client
        self.target_bucket = target_bucket or os.environ.get("COPY_TARGET_BUCKET", "")
        self.copy_queue_url = copy_queue_url or os.environ.get("COPY_QUEUE_URL", "")
        self.report_queue_url = report_queue_url or os.environ.get("REPORT_QUEUE_URL", "")
        self._client_factory = client_factory
        self._now = now or (lambda: datetime.now(UTC))
        self.remaining = remaining or (lambda: 900.0)
        self._hooks_env = hooks_env or _environment_hooks
        self._gate = gate
        self._webhook_errors: dict[str, dict[str, str]] = {}
        self._stats_cache: dict[str, tuple[float, dict[str, Any]]] = {}

    # ------------------------------------------------------------ plumbing

    def settings(self) -> cfg.Settings:
        try:
            return cfg.load_settings(self.connector_config)
        except cfg.ConfigError as exc:
            raise WorkerError(500, "CONNECTOR_MISCONFIGURED", str(exc)) from None

    def now(self) -> datetime:
        return self._now()

    def hooks_queue_url(self) -> str:
        return self._hooks_env().get("HOOKS_QUEUE_URL", "")

    def endpoint_url(self) -> str:
        return self._hooks_env().get("WEBHOOK_ENDPOINT_URL", "")

    def webhook_mode(self) -> bool:
        """Whether the connector runs in webhook mode now: the platform set its hooks queue
        and committed its webhook. The setting alone is not enough: a connector that asked
        for it keeps polling until the subscription works."""
        return box_webhooks.mode_active(self.rows, hooks_queue_url=self.hooks_queue_url())

    def hooks_paused(self) -> bool:
        return bool((self.rows.webhook_row() or {}).get("paused"))

    def check_webhooks(self, ctx: Ctx, *, deadline: float | None = None) -> dict[str, Any]:
        """The safety check of webhook mode: every watched folder has its webhook, as the
        connector wants it. Records the outcome on the ``WEBHOOK#`` row and, for a folder
        that cannot be restored, on its state row (health reads it there)."""
        check = box_webhooks.reconcile(
            ctx.client,
            self.rows,
            ctx.watched,
            self.endpoint_url(),
            deadline=deadline,
            now=lambda: now_iso(self._now()),
        )
        box_webhooks.record_check(self.rows, check, now=now_iso(self._now()))
        self._webhook_errors = check.errors
        return check.as_result()

    def _send_copy(self, message: dict[str, Any], delay: int = 0) -> None:
        if self._sqs is None:
            import boto3

            self._sqs = boto3.client("sqs")
        self._sqs.send_message(
            QueueUrl=self.copy_queue_url,
            MessageBody=json.dumps(message, separators=(",", ":")),
            DelaySeconds=max(0, min(900, int(delay))),
        )

    def _send_report(self, message: dict[str, Any], delay: int = 0) -> None:
        if self._sqs is None:
            import boto3

            self._sqs = boto3.client("sqs")
        self._sqs.send_message(
            QueueUrl=self.report_queue_url,
            MessageBody=json.dumps(message, separators=(",", ":")),
            DelaySeconds=max(0, min(900, int(delay))),
        )

    def s3(self) -> Any:
        if self._s3 is None:
            import boto3

            self._s3 = boto3.client("s3")
        return self._s3

    def ctx(self, settings: cfg.Settings) -> Ctx:
        return Ctx(
            rows=self.rows,
            client=self._client_factory(self.platform, settings),
            settings=settings,
            send_copy=self._send_copy,
            connector_id=self.connector_id,
            now=self._now,
            watched=self.rows.watched(),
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

    def _continue_walk(self, job_id: str) -> None:
        self._invoke_self({"action": "walk", "jobId": job_id})

    def _start_walk(self, ctx: Ctx, kind: str, folders: list[dict[str, Any]]) -> str:
        """Save a walk and have a fresh run of this function take it (the caller's run
        keeps its own time for what it is doing)."""
        job_id = walker.start_job(ctx, kind, folders)
        self._continue_walk(job_id)
        return job_id

    def _run_walk(self, ctx: Ctx, job_id: str) -> dict[str, Any]:
        return walker.run_job(ctx, self.platform, job_id, self.remaining, self._continue_walk)

    # ------------------------------------------------------------- actions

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
        except Exception as exc:  # noqa: BLE001 — mapped to the worker's error shape
            if isinstance(exc, (BoxSignInLost, NotSignedIn)):
                self.platform.forget_token(settings.integration_id)
            raise box_error(exc) from None

    def _do_stats(self, event: dict[str, Any], settings: cfg.Settings) -> dict[str, Any]:
        """Read-only: the numbers on the connector's page (:mod:`stats`)."""
        return stats_view.collect(
            self.rows,
            settings,
            now=self._now(),
            target_bucket=self.target_bucket,
            monotonic=time.monotonic(),
            cache=self._stats_cache,
            webhook_mode=self.webhook_mode(),
        )

    def _do_asset_update_retry(
        self, event: dict[str, Any], settings: cfg.Settings
    ) -> dict[str, Any]:
        """Queue the asset updates that gave up after 2 days again (:func:`facts.retry_given_up`)."""
        return facts.retry_given_up(
            self.ctx(settings), self._send_report if self.report_queue_url else None
        )

    # ---------------------------------------------------------- webhook mode

    def _do_webhook_activate(self, event: dict[str, Any], settings: cfg.Settings) -> dict[str, Any]:
        """The connectors service's activation (see :func:`box_webhooks.activate`)."""
        ctx = self.ctx(settings)
        budget = max(5.0, min(ACTIVATE_BUDGET_SECONDS, self.remaining() - 10.0))
        return box_webhooks.activate(
            lambda: ctx.client,
            self.rows,
            ctx.watched,
            event=event,
            hooks_queue_url=self.hooks_queue_url(),
            endpoint_url=self.endpoint_url(),
            connector_id=self.connector_id,
            gate=self._gate,
            deadline=time.monotonic() + budget,
            now=lambda: now_iso(self._now()),
        )

    def _do_webhook_deactivate(
        self, event: dict[str, Any], settings: cfg.Settings
    ) -> dict[str, Any]:
        """Delete this connector's Box webhooks (the service is turning webhook mode off, or
        undoing an activation). A webhook Box no longer has counts as deleted."""
        budget = max(5.0, min(DEACTIVATE_BUDGET_SECONDS, self.remaining() - 10.0))
        removal = box_webhooks.remove_all(
            lambda: self._client_factory(self.platform, settings),
            self.rows,
            deadline=time.monotonic() + budget,
        )
        return {"deleted": removal.removed, "left": removal.left, "pending": removal.pending}

    def _do_webhook_pause(self, event: dict[str, Any], settings: cfg.Settings) -> dict[str, Any]:
        """The connector was paused: the endpoint answers Box a retry, and hints that were
        already queued are dropped. Resume reads the change list from its saved position."""
        self.rows.update_webhook_row({"paused": True})
        return {"paused": True}

    def _do_webhook_resume(self, event: dict[str, Any], settings: cfg.Settings) -> dict[str, Any]:
        self.rows.update_webhook_row({"paused": False})
        return {"paused": False}

    def _do_tick(self, event: dict[str, Any], settings: cfg.Settings) -> dict[str, Any]:
        return self.tick(settings)

    def _do_observe(self, event: dict[str, Any], settings: cfg.Settings) -> dict[str, Any]:
        return self.observe(_folder_ref(event), settings)

    def _do_release(self, event: dict[str, Any], settings: cfg.Settings) -> dict[str, Any]:
        ref = _folder_ref(event)
        # Its assets stay. A later watch of the folder walks it again from the ledger.
        self.rows.set_source_state(ref, {}, removes=("initial_walk_at",))
        # The connectors API removed the folder's row before this call, so ``watched`` no
        # longer holds it: copies already running for files nothing else covers stop, and
        # the ones still queued stop when the copy function reads them.
        stopped = cleanup.release_folder(
            self.rows,
            self.s3(),
            bucket=self.target_bucket,
            prefix=settings.destination_prefix,
            watched=self.rows.watched(),
            deadline=time.monotonic() + max(0.0, self.remaining() - 30.0),
        )
        removed = self._release_webhook(ref, settings)
        return {"sourceRef": ref, "released": True, "webhookRemoved": removed, **stopped}

    def _release_webhook(self, ref: str, settings: cfg.Settings) -> bool:
        """Unwatching a folder removes its Box webhook (the root: those of its top-level
        folders). A Box that does not answer leaves it on the folder's row, and the next
        safety check removes it."""
        if ref == scope.ROOT_FOLDER_ID:
            targets = [
                r for r, st in self.rows.source_states().items() if st.get(box_webhooks.ROOT_CHILD)
            ]
        else:
            targets = [ref] if self.rows.source_state(ref).get("webhook_id") else []
        if not targets:
            return False
        removed = False
        try:
            client = self._client_factory(self.platform, settings)
            for target in targets:
                removed = box_webhooks.remove_folder(client, self.rows, target) or removed
        except BoxSignInLost:
            raise
        except Exception as exc:  # noqa: BLE001 — the safety check removes it
            logger.warning(
                "Box webhook not removed on unwatch",
                extra={"error_type": type(exc).__name__},
            )
        if removed:
            box_webhooks.refresh_counts(self.rows, self.rows.watched())
        return removed

    def _do_cleanup(self, event: dict[str, Any], settings: cfg.Settings) -> dict[str, Any]:
        """The connectors API's delete: one bounded step of the cleanup (``cleanup.run``)."""
        try:
            asked = float(event.get("budgetSeconds") or CLEANUP_MAX_BUDGET_SECONDS)
        except (TypeError, ValueError):
            raise invalid("budgetSeconds must be a number") from None
        budget = max(1.0, min(asked, CLEANUP_MAX_BUDGET_SECONDS, self.remaining() - 5.0))
        return cleanup.run(
            self.rows,
            self.s3(),
            bucket=self.target_bucket,
            prefix=settings.destination_prefix,
            now=self._now,
            budget_seconds=budget,
            webhooks=lambda deadline: self._remove_webhooks(settings, deadline),
        )

    def _remove_webhooks(self, settings: cfg.Settings, deadline: float) -> int:
        """The delete's step for Box webhooks: how many are still to remove (0 when none).
        A lost sign-in or a vanished integration cannot be helped from here: those webhooks
        stay in Box, where a call to the revoked endpoint disables them."""
        try:
            removal = box_webhooks.remove_all(
                lambda: self._client_factory(self.platform, settings),
                self.rows,
                deadline=deadline,
                give_up=(BoxSignInLost, NotSignedIn, BoxNoAccess),
            )
        except PlatformError as exc:
            if exc.status in (400, 404):
                return 0
            raise
        return removal.pending

    def _do_walk(self, event: dict[str, Any], settings: cfg.Settings) -> dict[str, Any]:
        job_id = event.get("jobId")
        if not isinstance(job_id, str) or not job_id:
            raise invalid("jobId is required")
        return self._run_walk(self.ctx(settings), job_id)

    def _do_list_available_sources(
        self, event: dict[str, Any], settings: cfg.Settings
    ) -> dict[str, Any]:
        return catalog.list_available_sources(
            self._client_factory(self.platform, settings),
            parent=event.get("parent"),
            query=event.get("query"),
            cursor=event.get("cursor"),
            limit=event.get("limit"),
        )

    def _do_check_watchable(self, event: dict[str, Any], settings: cfg.Settings) -> dict[str, Any]:
        return catalog.check_watchable(
            self._client_factory(self.platform, settings), event.get("sourceRef")
        )

    # ---------------------------------------------------------------- observe

    def observe(self, ref: str, settings: cfg.Settings) -> dict[str, Any]:
        """A folder was watched: take the change list's position, record where the folder
        sits, then walk it once."""
        ctx = self.ctx(settings)
        row = ctx.watched.get(ref)
        if row is None:
            return {"sourceRef": ref, "skipped": "not watched"}
        try:
            meta = ctx.client.get_folder(ref, walker.FOLDER_FIELDS)
        except (BoxNotFound, BoxGone):
            self._source_error(ref, "SOURCE_NOT_FOUND", "The Box folder does not exist")
            raise WorkerError(404, "SOURCE_NOT_FOUND", "The Box folder does not exist") from None
        placed = scope.placed_in(meta.get("path_collection"))
        state = self.rows.source_state(ref)
        self.rows.set_source_state(
            ref, {"folder_name": str(meta.get("name") or ""), "ancestors": list(placed.ancestors)}
        )
        if not (self.rows.stream() or {}).get("position"):
            # The position first, then the walk: a change made during the walk is read
            # from the change list afterwards, and judging it twice is harmless.
            page = ctx.client.get_events("now")
            self.rows.update_stream(
                {"position": page.next_stream_position, "polled_at": now_iso(self._now())}
            )
        self._watch_in_box(ctx, ref)
        if state.get("initial_walk_at") or self._walking(ref):
            return {"sourceRef": ref, "walked": False}
        baseline = not scope.import_existing(row)
        job_id = walker.start_job(
            ctx, walker.KIND_OBSERVE, [{"ref": ref, "folder": ref, "baseline": baseline}]
        )
        return {"sourceRef": ref, "walked": True, **self._run_walk(ctx, job_id)}

    def _watch_in_box(self, ctx: Ctx, ref: str) -> None:
        """In webhook mode a folder that is watched gets its Box webhook before its first
        walk, so a change made during the walk is announced too. A watched root gets one on
        each top-level folder (the same check as the safety check). A Box that refuses or
        does not answer leaves the folder on the change list; the safety check tries again."""
        if not self.webhook_mode():
            return
        try:
            if ref == scope.ROOT_FOLDER_ID:
                self.check_webhooks(ctx)
                return
            if not scope.can_have_webhook(ref):
                return
            box_webhooks.ensure_folder(
                ctx.client, self.rows, ref, self.endpoint_url(), now=lambda: now_iso(self._now())
            )
            box_webhooks.refresh_counts(self.rows, ctx.watched)
        except BoxSignInLost:
            raise
        except BoxError as exc:
            logger.warning(
                "Box webhook not created for a watched folder",
                extra={"error_type": type(exc).__name__},
            )

    def _walking(self, ref: str) -> bool:
        for job in self.rows.walks():
            cursor = job.get("cursor") or {}
            if cursor.get("ref") == ref or any(
                item.get("ref") == ref for item in job.get("queue") or ()
            ):
                return True
        return False

    def _source_error(self, ref: str, code: str, message: str) -> None:
        state = self.rows.source_state(ref)
        self.rows.set_source_state(
            ref,
            {
                "error": {"code": code, "message": message},
                "failure_count": int(state.get("failure_count") or 0) + 1,
            },
        )

    # ------------------------------------------------------------------- tick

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

    def tick(self, settings: cfg.Settings) -> dict[str, Any]:
        """The scheduled run: see the module docstring. Never raises for Box: a failure is
        on every watched folder's state row, where connector health reads it."""
        ctx = self.ctx(settings)
        if not ctx.watched:
            return {"watched": 0}
        if not self._lock():
            return {"watched": len(ctx.watched), "skipped": "another tick is running"}
        result: dict[str, Any] = {"watched": len(ctx.watched)}
        error: WorkerError | None = None
        webhook_mode = self.webhook_mode()
        self._webhook_errors = {}
        try:
            result["walks"] = self._keep_walks_going(ctx)
            result["changes"] = changes.run(
                ctx, lambda kind, folders: self._start_walk(ctx, kind, folders), self.remaining
            )
            if webhook_mode:
                result["webhooks"] = self.check_webhooks(
                    ctx, deadline=time.monotonic() + max(10.0, self.remaining() - 60.0)
                )
            result["scheduled"] = self._scheduled_sync(ctx)
            result["stale"] = files.requeue_stale(ctx)
            result["facts"] = facts.report_pending(ctx, self.platform)
        except Exception as exc:  # noqa: BLE001 — recorded on the folders, tried again next tick
            if isinstance(exc, (BoxSignInLost, NotSignedIn)):
                self.platform.forget_token(settings.integration_id)
            error = box_error(exc)
            result["error"] = error.as_error()
            logger.warning(
                "Tick failed",
                extra={"code": error.code, "error_type": type(exc).__name__},
            )
        finally:
            self._unlock()
        self._stamp(ctx, settings, error, webhook_mode=webhook_mode)
        return result

    def _stamp(
        self,
        ctx: Ctx,
        settings: cfg.Settings,
        error: WorkerError | None,
        *,
        webhook_mode: bool = False,
    ) -> None:
        """``observed_at`` on every watched folder, and the outcome beside it. In webhook
        mode the tick is the safety check, so a folder is expected to be observed that
        often (health reads the interval), and a folder whose webhook cannot be restored
        carries that as its error."""
        now = now_iso(self._now())
        states = self.rows.source_states()
        minutes = (
            settings.reconcile_interval_minutes if webhook_mode else settings.poll_interval_minutes
        )
        for ref in ctx.watched:
            sets: dict[str, Any] = {"observed_at": now, "report_interval": minutes * 60}
            removes: list[str] = []
            problem = self._webhook_errors.get(ref)
            if error is None and problem is None:
                sets.update({"succeeded_at": now, "failure_count": 0})
                removes.append("error")
            elif error is None and problem is not None:
                sets.update(
                    {
                        "succeeded_at": now,
                        "error": {"code": problem["code"], "message": problem["message"]},
                        "failure_count": int(states.get(ref, {}).get("failure_count") or 0) + 1,
                    }
                )
            else:
                sets["error"] = {"code": error.code, "message": error.message}
                sets["failure_count"] = int(states.get(ref, {}).get("failure_count") or 0) + 1
            self.rows.set_source_state(ref, sets, removes)

    def _keep_walks_going(self, ctx: Ctx) -> dict[str, int]:
        """Start the first walk of a folder that has none, and another run of a walk that
        went quiet (its run was lost)."""
        started = resumed = 0
        now = self._now()
        busy: set[str] = set()
        for job in self.rows.walks():
            cursor = job.get("cursor") or {}
            if cursor.get("ref"):
                busy.add(str(cursor["ref"]))
            busy.update(str(item["ref"]) for item in job.get("queue") or () if item.get("ref"))
            updated = _parse(job.get("updated_at"))
            if updated is None or now - updated >= WALK_STALLED_AFTER:
                self.rows.save_walk(str(job["job_id"]), {"updated_at": now_iso(now)})
                self._continue_walk(str(job["job_id"]))
                resumed += 1
        states = self.rows.source_states()
        for ref in ctx.watched:
            if ref in busy or states.get(ref, {}).get("initial_walk_at"):
                continue
            self._invoke_self({"action": "observe", "sourceRef": ref})
            started += 1
        return {"started": started, "resumed": resumed}

    def _scheduled_sync(self, ctx: Ctx) -> bool:
        every = _FULL_SYNC_EVERY.get(ctx.settings.full_sync_schedule)
        if every is None:
            return False
        stream = self.rows.stream() or {}
        last = _parse(stream.get("full_sync_at"))
        now = self._now()
        if last is not None and now - last < every:
            return False
        self.rows.update_stream({"full_sync_at": now_iso(now)})
        if last is None:
            return False  # the first schedule starts counting; the folders were just walked
        folders = [{"ref": ref, "folder": ref} for ref in ctx.watched]
        self._start_walk(ctx, walker.KIND_SCHEDULED, folders)
        return True

    # ------------------------------------------------------------------- sync

    def _do_sync(self, event: dict[str, Any], settings: cfg.Settings) -> dict[str, Any]:
        """``POST /connectors/{id}/sync``: walk every watched folder (or ``sourceRef``)."""
        sync_id = _sync_id(event)
        ctx = self.ctx(settings)
        given = event.get("sourceRef")
        refs = [str(given)] if given else list(ctx.watched)
        refs = [ref for ref in refs if ref in ctx.watched]
        if not refs:
            self.platform.report_sync(
                sync_id, status="completed", message="No folder is watched, so nothing was synced"
            )
            return {"syncId": sync_id, "folders": 0}
        syncjob.create(self.rows, sync_id, str(given) if given else None, self._now())
        job_id = walker.start_job(
            ctx,
            walker.KIND_SYNC,
            [{"ref": ref, "folder": ref, "force": True} for ref in refs],
            sync_id=sync_id,
        )
        try:
            return {"syncId": sync_id, "folders": len(refs), **self._run_walk(ctx, job_id)}
        except Exception as exc:  # noqa: BLE001 — the platform's job must end
            error = box_error(exc)
            self.platform.report_sync(
                sync_id, status="failed", message=f"{error.code}: {error.message}"[:500]
            )
            raise

    def _do_sync_retry(self, event: dict[str, Any], settings: cfg.Settings) -> dict[str, Any]:
        """The failure list's retry: queue the named files' copies again."""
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
        file_id = scope.file_id_of(ctx.settings.destination_prefix, key)
        if file_id is None:
            return "The key does not name a Box file"
        try:
            meta = ctx.client.get_file(file_id, ITEM_FIELDS)
        except (BoxNotFound, BoxGone):
            return "The file is not in Box any more"
        except BoxSignInLost:
            raise
        except BoxError as exc:
            return box_error(exc).message
        placed = scope.placed_in(meta.get("path_collection"))
        ref = scope.covering_ref(placed, ctx.watched)
        if ref is None:
            return "The file is not in a watched folder"
        outcome = changes.files.consider(
            ctx, meta, placed, ref=ref, force=True, sync_id=sync_id, retry_key=key
        )
        if outcome in (changes.files.ENQUEUED_NEW, changes.files.ENQUEUED_UPDATE):
            return None
        return "The file did not need copying"


def _folder_ref(event: dict[str, Any]) -> str:
    ref = event.get("sourceRef")
    if not isinstance(ref, str) or not ref.isdigit():
        raise invalid("sourceRef must be a Box folder id")
    return ref


def _sync_id(event: dict[str, Any]) -> str:
    sync_id = event.get("syncId")
    if not isinstance(sync_id, str) or not sync_id:
        raise invalid("syncId is required")
    return sync_id


def _parse(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")) if value else None
    except ValueError:
        return None


# ---------------------------------------------------------------------------- Lambda


def _answer(worker: Worker, event: Any) -> dict[str, Any]:
    try:
        if not isinstance(event, dict):
            raise invalid("the payload must be an object")
        return {"ok": True, "result": worker.dispatch(event)}
    except WorkerError as exc:
        return {"ok": False, "error": exc.as_error()}
    except Exception as exc:  # noqa: BLE001 — the caller gets a status, never a stack
        logger.error("Worker action failed", extra=_failure_facts(event, exc))
        return {"ok": False, "error": box_error(exc).as_error()}


def _failure_facts(event: Any, exc: BaseException) -> dict[str, str]:
    """What a failed action's log line says: the action, the error's class and, for an
    AWS or Box refusal, its code and operation. Never the message (it can carry a URL or
    an identifier) and never a stack."""
    facts = {
        "action": str(event.get("action") or "") if isinstance(event, dict) else "",
        "error_type": type(exc).__name__,
    }
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        facts["error_code"] = str((response.get("Error") or {}).get("Code") or "")
    elif isinstance(getattr(exc, "code", None), str):
        facts["error_code"] = str(exc.code)
    operation = getattr(exc, "operation_name", None)
    if isinstance(operation, str) and operation:
        facts["operation"] = operation
    return facts


_WORKER: Worker | None = None


def _worker(context: Any) -> Worker:
    global _WORKER  # noqa: PLW0603 — one worker per container
    import boto3

    if _WORKER is None:
        _WORKER = Worker(
            table=boto3.resource("dynamodb").Table(os.environ["CONNECTORS_TABLE"]),
            pk=os.environ["CONNECTOR_STATE_PK"],
            connector_config=os.environ.get("CONNECTOR_CONFIG"),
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
        _WORKER.remaining = lambda: budget - (time.monotonic() - started)
    return _WORKER


def handler(event: Any, context: Any) -> dict[str, Any]:
    import hooks

    worker = _worker(context)
    if hooks.is_sqs_event(event):
        return hooks.handle_batch(worker, event)
    action = event.get("action") if isinstance(event, dict) else None
    result = _answer(worker, event)
    logger.info(
        "Worker action finished",
        extra={
            "action": action,
            "ok": result["ok"],
            **({"code": result["error"]["code"]} if not result["ok"] else {}),
        },
    )
    return result


__all__ = ["ACTIONS", "Worker", "box_error", "handler"]
