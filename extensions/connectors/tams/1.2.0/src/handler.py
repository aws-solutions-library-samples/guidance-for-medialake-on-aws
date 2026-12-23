"""TAMS connector 1.2.0 — receives, translates and publishes; the TAMS pipelines process.

The connector watches many TAMS Sources; each becomes one asset when it is watched. In
1.0.0 the worker does no processing of its own: it
turns what the store says, or what a poll reads, into **TAMS events** on the platform bus
(:mod:`tams_events`), one per asset, and the Default TAMS Pipeline and the TAMS Webhook
Pipeline (package ``tams-default-pipelines``) write the timeline, the derived assets,
their own store Sources and the renditions. The platform invokes this worker with
``{"action": ...}`` (each action is one entry of :data:`ACTION_TABLE`; the worker is built
from one :class:`worker_input.WorkerInput`):

* ``tick`` — every ``pollIntervalMinutes`` (poll mode) or ``reconcileIntervalMinutes``
  (webhook mode) (Scheduler): in webhook mode queue one ``check`` of the store webhook
  on the hooks queue, then invoke this function asynchronously with ``{"action":
  "reconcile", "sourceRef": ...}`` for each watched source;
* ``reconcile`` — the tick's work on one source (:mod:`reconcile`): the poller (poll
  mode) or the missed-segment sweep (webhook mode), ``TamsSourceIdle``,
  ``TamsRenditionsRefreshDue``, and the status fields connector health reads;
* ``observe`` — sent by the connectors API when a source is watched: register the
  source's asset and publish ``TamsSourceWatched`` (:mod:`register`);
* ``republish`` — the connector page's "Process again from": one
  ``TamsFlowSegmentsAdded`` (``observed_by: republish``) with the stored head and
  ``reprocess_from``;
* ``list_available_sources`` — the store's Sources, by label (:mod:`catalog`);
* ``read_range`` — a live or ranged window of a source's media as tracks
  (:mod:`read_range`), unchanged;
* ``release`` — after a source is unwatched, publish its ``TamsSourceIdle {complete}`` at
  the last published head (:mod:`release`);
* ``check_watchable`` — whether a Source may be watched: one this deployment created for
  a derived asset answers ``409 SOURCE_CREATED_BY_MEDIA_LAKE``;
* ``webhook_activate`` / ``webhook_deactivate`` — register or delete the store webhook of
  webhook mode (synchronous, from the connectors service's provisioning worker;
  :mod:`webhook`);
* ``webhook_rotate``, ``webhook_pause``, ``webhook_resume`` — queue a ``rotate``,
  ``pause`` or ``resume`` message on the hooks queue (asynchronous, from the connectors
  API), so the change runs in order with every other change to the store webhook.

An SQS event is a batch of the connector's hooks FIFO queue: :mod:`translator` publishes
each delivery at once, one event per delivery and watched source, and runs the queued
webhook controls. **Webhook mode** (:func:`webhook.webhook_mode`: the hooks queue is set
and the ``WEBHOOK#`` row is ``active``, ``repairing`` or ``degraded``); everything else
polls. A row that is committed while ``HOOKS_QUEUE_URL`` is unset (a lost environment) is
marked ``degraded`` with ``WEBHOOK_WORKER_UNCONFIGURED`` on every tick, and the worker
polls.

Every TAMS event is published through ``shared_utilities.events.publish_ordered_events``
with its ordering key ``event_group_id = {connector_id}:{source_ref}`` and a deterministic
``deduplication_id``. The worker role's ``events:PutEvents`` is
conditioned on ``events:source = media-lake.connectors`` and these detail types.

Each invocation counts the store requests it made (``TamsStoreRequests{Mode}``,
:mod:`store_metrics`). Every answer is ``{"ok": true, "result": {...}}`` or ``{"ok":
false, "error": {"status", "code", "message"}}``; nothing is raised to Lambda, so an
asynchronous action is never retried behind the next tick's back and a synchronous
caller always gets a status to pass through. Each action on one source logs one
``worker.invocation`` line (``invocation_object_key`` = the ``sourceRef``,
``invocation_origin``, ``invocation_outcome``, ``invocation_error_code``,
``invocation_duration_ms``), which the connector's invocation stream reads.

The store's credentials come from the connector's TAMS integration
(``POST /integrations/{id}/resolve`` → Secrets Manager) and are held per container, with
the client's OAuth token, for :data:`CLIENT_TTL_SECONDS`. The write integration
(``writeIntegrationId``) is used for the store webhook only. Segment URLs are the store's
presigned URLs and are never logged.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from typing import Any

import tams_events as ev
import translator
from aws_lambda_powertools import Logger
from catalog import list_available_sources
from config import ConfigError, Settings, load_settings
from errors import WorkerError, invalid
from platform_api import Platform, PlatformError
from read_range import read_range
from reconcile import Job, event_report_interval
from register import refuse_own_source, register
from release import release
from shared_utilities.event_constants import EventTypes
from shared_utilities.events import publish_ordered_events
from shared_utilities.http_client import RETRY_DISABLED
from shared_utilities.http_exceptions import (
    HttpClientError,
    HttpNetworkError,
    HttpNotFoundError,
    HttpTimeoutError,
    HttpUnauthorizedError,
)
from shared_utilities.live_sources.metrics import LiveSourceMetrics
from shared_utilities.tams import TamsAuthenticationError, TamsResponseError
from shared_utilities.tams.credentials import store_host
from shared_utilities.tams.derived_source import DerivedSourceContext
from state import (
    DEGRADED,
    EFFECTIVE_STATES,
    WebhookRow,
    WebhookRowChanged,
    load_state,
    partition,
    save_webhook_row,
    source_ref_of,
    watched_sources,
)
from store_metrics import RequestCounter, counted_factory
from topology_probe import TopologyUnavailable, probe
from webhook import (
    DEACTIVATE_TIMEOUT_SECONDS,
    WEBHOOK_NOT_ACTIVE,
    WEBHOOK_WORKER_UNCONFIGURED,
    Hooks,
    HooksEnv,
    anonymous_gate,
    dedupe_id,
    webhook_mode,
)
from worker_input import WorkerInput
from write_access import WriteRefused, check_write_config, check_write_integration

logger = Logger(service="tams-connector")

#: A warm container reuses its store client — and the client's OAuth token — this long,
#: so a rotated secret is picked up within it and the credential-access audit records
#: one resolution per interval rather than one per call.
CLIENT_TTL_SECONDS = 600
#: ``integration_id -> (expires_at, client, endpoint)``, per container.
_CLIENTS: dict[str, tuple[float, Any, str]] = {}

#: ``sourceRef`` is opaque to the platform; for TAMS it is the Source id.
_SOURCE_ID = re.compile(r"^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")
#: A media position in ns, as a decimal string.
_NS = re.compile(r"^(0|[1-9][0-9]{0,24})$")

#: The actions on one source: each logs one ``worker.invocation`` line.
SOURCE_ACTIONS = ("observe", "reconcile", "republish", "read_range", "release")
#: ``invocation_outcome`` of a source action that succeeded.
_DONE = {
    "observe": "registered",
    "reconcile": "reconciled",
    "republish": "republished",
    "read_range": "served",
    "release": "released",
}
#: What the tick puts on the actions it starts, so the invocation says who started it.
TICK_ORIGIN = "tick"
#: The write integration's entry in the client cache (beside the read integration's).
WRITE_KEY = "write:"


def store_error(exc: BaseException) -> WorkerError:
    """A store (or credential) failure as the worker's error, without URLs or secrets."""
    if isinstance(exc, WorkerError):
        return exc
    if isinstance(exc, PlatformError):
        return WorkerError(502, "INTEGRATION_UNAVAILABLE", str(exc))
    if isinstance(exc, (TamsAuthenticationError, HttpUnauthorizedError)):
        return WorkerError(
            502, "STORE_AUTH_FAILED", "the store refused the integration's credentials"
        )
    if isinstance(exc, (HttpTimeoutError, HttpNetworkError)):
        return WorkerError(504, "STORE_UNAVAILABLE", "the store did not answer")
    if isinstance(exc, HttpNotFoundError):
        return WorkerError(404, "STORE_NOT_FOUND", "the store has no such resource")
    if isinstance(exc, HttpClientError):
        status = getattr(exc, "upstream_status_code", None)
        return WorkerError(502, "STORE_UNAVAILABLE", f"the store answered {status or 'an error'}")
    if isinstance(exc, TamsResponseError):
        return WorkerError(502, "STORE_RESPONSE_INVALID", str(exc))
    return WorkerError(500, "INTERNAL_ERROR", "the connector worker failed")


#: Who started an action, as its ``worker.invocation`` line says.
ORIGINS = (TICK_ORIGIN, "api")


def _origin(event: dict[str, Any]) -> str:
    return TICK_ORIGIN if event.get("origin") == TICK_ORIGIN else "api"


def invocation_line(ref: str, *, origin: str, outcome: str, code: str, duration_ms: float) -> None:
    """One ``worker.invocation`` log line for an action on one source."""
    logger.info(
        "worker.invocation",
        extra={
            "invocation_object_key": ref.lower(),
            "invocation_origin": origin if origin in ORIGINS else "api",
            "invocation_outcome": outcome,
            "invocation_error_code": code,
            "invocation_duration_ms": round(duration_ms, 1),
        },
    )


def _source_ref(event: dict[str, Any]) -> str:
    ref = event.get("sourceRef")
    if not isinstance(ref, str) or not _SOURCE_ID.fullmatch(ref):
        raise invalid("sourceRef must be a TAMS Source id")
    return ref.lower()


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
        client_factory: Callable[[Any], Any] | None = None,
        bounded_client_factory: Callable[[Any], Any] | None = None,
        client_cache: dict[str, tuple[float, Any, str]] | None = None,
        now: Callable[[], datetime] | None = None,
        clock: Callable[[], float] = time.time,
        metrics: LiveSourceMetrics | None = None,
        deployment: str = "",
        hooks_env: HooksEnv | None = None,
        sqs_client: Any = None,
        secrets_client: Any = None,
        gate: Callable[[str], tuple[int, Any]] = anonymous_gate,
        sleep: Callable[[float], None] = time.sleep,
        publisher: Callable[..., Any] | None = None,
    ) -> None:
        self.table = table
        self.pk = pk
        self.connector_config = connector_config
        self.platform = platform
        self._lambda = lambda_client
        self.function_name = function_name
        #: Store requests made by this invocation (``TamsStoreRequests{Mode}``).
        self.requests = RequestCounter()
        self.client_factory = client_factory or counted_factory(self.requests)
        #: ``webhook_deactivate``'s client: 10 s, never retried.
        self.bounded_client_factory = bounded_client_factory or counted_factory(
            self.requests, timeout_seconds=DEACTIVATE_TIMEOUT_SECONDS, retry_policy=RETRY_DISABLED
        )
        #: The ingest mode this invocation ran in (``poll`` | ``webhook``).
        self.mode = "poll"
        self._clients = _CLIENTS if client_cache is None else client_cache
        self._now = now or (lambda: datetime.now(UTC))
        self._clock = clock
        self.metrics = metrics or LiveSourceMetrics(str(getattr(platform, "connector_id", "")))
        self.events = ev.metrics_for(self.metrics)
        #: ``shared_utilities.events.publish_ordered_events`` unless a test injects one.
        self.publisher = publisher
        self.deployment = deployment
        self.tenant_id = str(getattr(platform, "tenant_id", "") or "")
        self.connector_id = str(getattr(platform, "connector_id", "") or "")
        #: Who this deployment is, for recognising its derived assets' own store Sources.
        self.derived_context = DerivedSourceContext(
            deployment=deployment, tenant_id=self.tenant_id, connector_id=self.connector_id
        )
        self._sqs = sqs_client
        self._secrets = secrets_client
        self.hooks = Hooks(
            table=table,
            pk=pk,
            env=hooks_env or HooksEnv(),
            tenant_id=self.tenant_id,
            connector_id=self.connector_id,
            deployment=deployment,
            sqs=self._sqs_client,
            secrets=self._secrets_client,
            gate=gate,
            now=self._now,
            metrics=self.metrics,
            sleep=sleep,
        )

    @classmethod
    def from_input(cls, inputs: WorkerInput, **collaborators: Any) -> Worker:
        """The worker for one deployment's inputs; ``collaborators`` are test doubles."""
        return cls(
            **{
                "table": inputs.table,
                "pk": inputs.pk,
                "connector_config": inputs.connector_config,
                "platform": inputs.platform,
                "deployment": inputs.deployment,
                "function_name": inputs.function_name,
                "hooks_env": inputs.hooks_env,
                # The platform bus the TAMS events go to (the role's PutEvents names it).
                "publisher": partial(publish_ordered_events, event_bus_name=inputs.event_bus_name),
                **collaborators,
            }
        )

    # ------------------------------------------------------------ plumbing

    def _sqs_client(self) -> Any:
        if self._sqs is None:
            import boto3

            self._sqs = boto3.client("sqs")
        return self._sqs

    def _secrets_client(self) -> Any:
        if self._secrets is None:
            import boto3

            self._secrets = boto3.client("secretsmanager")
        return self._secrets

    def _publish_kwargs(self) -> dict[str, Any]:
        out: dict[str, Any] = {"metrics": self.events}
        if self.publisher is not None:
            out["publisher"] = self.publisher
        return out

    def settings(self) -> Settings:
        try:
            return load_settings(self.connector_config)
        except ConfigError as exc:
            raise WorkerError(500, "CONNECTOR_MISCONFIGURED", str(exc)) from None

    def store(self, settings: Settings) -> tuple[Any, str]:
        """``(client, endpoint)`` for the connector's integration, resolved once per TTL."""
        cached = self._clients.get(settings.integration_id)
        if cached is not None and self._clock() < cached[0]:
            return cached[1], cached[2]
        config = self.platform.tams_config(settings.integration_id)
        client = self.client_factory(config)
        self._clients[settings.integration_id] = (
            self._clock() + CLIENT_TTL_SECONDS,
            client,
            config.endpoint,
        )
        return client, config.endpoint

    def write_client(
        self, settings: Settings, *, factory: Callable[[Any], Any] | None = None
    ) -> Any:
        """The write integration's client for the store webhook, after its checks
        (another integration, the same store, read and write, never admin). Cached; a
        ``factory`` client (the bounded one of ``webhook_deactivate``) never is."""
        write_id = check_write_integration(settings)
        key = f"{WRITE_KEY}webhook:{write_id}"
        cached = self._clients.get(key)
        if factory is None and cached is not None and self._clock() < cached[0]:
            return cached[1]
        _client, read_endpoint = self.store(settings)
        config = self.platform.tams_config(write_id)
        check_write_config(config, read_endpoint=read_endpoint)
        if factory is not None:
            return factory(config)
        client = self.client_factory(config)
        self._clients[key] = (self._clock() + CLIENT_TTL_SECONDS, client, config.endpoint)
        return client

    def webhook_client(
        self, settings: Settings, *, bounded: bool = False
    ) -> Callable[[], tuple[Any, str]]:
        """Resolve the write integration for the store webhook on first use:
        ``(client, store host)``, or ``400 WRITE_INTEGRATION_*``."""

        def resolve() -> tuple[Any, str]:
            try:
                client = self.write_client(
                    settings, factory=self.bounded_client_factory if bounded else None
                )
            except WriteRefused as exc:
                raise WorkerError(400, exc.code, exc.message) from None
            _read, endpoint = self.store(settings)
            return client, store_host(endpoint)

        return resolve

    def _forget(self, settings: Settings, exc: BaseException) -> None:
        # A refused credential is resolved afresh next time (a rotated secret, an
        # edited integration) rather than retried on a stale client.
        if isinstance(exc, (TamsAuthenticationError, HttpUnauthorizedError, PlatformError)):
            self._clients.pop(settings.integration_id, None)

    def _recorded(self, settings: Settings) -> Callable[[BaseException], WorkerError]:
        def mapped(exc: BaseException) -> WorkerError:
            self._forget(settings, exc)
            return store_error(exc)

        return mapped

    # ------------------------------------------------------------- actions

    def dispatch(self, event: dict[str, Any], request_id: str = "") -> dict[str, Any]:
        action = event.get("action")
        request_id = request_id or uuid.uuid4().hex
        entry = ACTION_TABLE.get(action) if isinstance(action, str) else None
        if entry is None:
            raise WorkerError(400, "UNKNOWN_ACTION", f"unknown action {action!r}")
        if not entry.needs_settings:
            return entry.run(self, Call(event, None, request_id))
        settings = self.settings()
        try:
            return entry.run(self, Call(event, settings, request_id))
        except WorkerError:
            raise
        except Exception as exc:  # noqa: BLE001 — mapped to the worker's error shape
            self._forget(settings, exc)
            raise store_error(exc) from None

    def queue_control(self, kind: str, request_id: str) -> dict[str, Any]:
        """Queue a ``rotate``, ``pause`` or ``resume`` message (webhook mode only)."""
        is_webhook, _row = self.hooks.mode()
        if not is_webhook:
            raise WorkerError(409, WEBHOOK_NOT_ACTIVE, "the connector is not in webhook mode")
        self.mode = "webhook"
        message: dict[str, Any] = {"v": 1, "kind": kind}
        if kind == "rotate":
            message["requestId"] = request_id[:128]
        self.hooks.enqueue(message, dedupe_id(kind, request_id))
        return {"queued": kind}

    def register(self, ref: str, settings: Settings) -> dict[str, Any]:
        """Register one watched source's asset (:func:`register.register`)."""
        return register(
            ref,
            table=self.table,
            pk=self.pk,
            platform=self.platform,
            store=lambda: self.store(settings),
            store_error=self._recorded(settings),
            deployment=self.deployment,
            complete_after_seconds=settings.complete_after_seconds,
            clock_kind=settings.clock_kind,
            clock_offset_seconds=settings.clock_offset_seconds,
            mode=self.mode,
            now=self._now(),
            **self._publish_kwargs(),
        )

    def reconcile(self, ref: str, settings: Settings) -> dict[str, Any]:
        """The tick's work on one source (:class:`reconcile.Job`); never raises for the
        store: a failed read is on the state row."""
        row = self.hooks.row()
        is_webhook = webhook_mode(self.hooks.env, row)
        self.mode = "webhook" if is_webhook else "poll"
        state = load_state(self.table, self.pk, ref)
        if state.asset_id and not state.store:
            # A source watched by an earlier worker has its asset but none of
            # what 1.0.0 registration stores (the store, the playing flows), so the Job
            # would skip it as unregistered on every tick after the upgrade. Registering
            # again finds the same asset by its source location and fills the row in.
            try:
                registered = self.register(ref, settings)
            except WorkerError as exc:  # recorded on the row by register
                return {"sourceRef": ref, "skipped": "not registered", "code": exc.code}
            logger.info(
                "Source watched on an earlier version registered",
                extra={"source_ref": ref, "asset_id": registered.get("assetId")},
            )
            return {**registered, "reregistered": True}
        return Job(
            table=self.table,
            pk=self.pk,
            settings=settings,
            tenant_id=self.tenant_id,
            connector_id=self.connector_id,
            webhook=is_webhook,
            row=row,
            now=self._now(),
            store=lambda: self.store(settings),
            store_error=self._recorded(settings),
            metrics=self.events,
            publisher=self.publisher,
        ).run(ref)

    def republish(
        self, event: dict[str, Any], settings: Settings, request_id: str
    ) -> dict[str, Any]:
        """ "Process again from": one ``TamsFlowSegmentsAdded`` with the stored head and
        ``reprocess_from`` (``since``), which the timeline node uses instead of its stored
        head. Synchronous, from ``POST /connectors/{id}/sources/{ref}/republish``."""
        ref = _source_ref(event)
        since = event.get("since")
        if not isinstance(since, str) or not _NS.fullmatch(since):
            raise invalid("since must be a media position in nanoseconds")
        given = event.get("requestId")
        request_id = given if isinstance(given, str) and given else request_id
        state = load_state(self.table, self.pk, ref)
        if not state.asset_id or not state.store or state.head is None:
            raise WorkerError(
                409, "SOURCE_NOT_OBSERVED", "The source has no published media to process again"
            )
        if int(since) > state.head:
            raise invalid("since is after the newest media the connector published")
        row = self.hooks.row()
        is_webhook = webhook_mode(self.hooks.env, row)
        self.mode = "webhook" if is_webhook else "poll"
        flow_id = state.playing_flow_ids[0] if state.playing_flow_ids else None
        if flow_id is None:
            raise WorkerError(409, "SOURCE_NOT_OBSERVED", "The source has no playing flow yet")
        pending = ev.build(
            EventTypes.TAMS_FLOW_SEGMENTS_ADDED,
            ev.Envelope(
                tenant_id=self.tenant_id,
                connector_id=self.connector_id,
                asset_id=state.asset_id,
                source_ref=ref,
                store=state.store,
                mode=self.mode,
            ),
            tams_event_type="flows/segments_added",
            observed_by=ev.REPUBLISH,
            observed_at=self._now(),
            deduplication_id=ev.request_key(request_id, state.asset_id),
            payload={
                "flow_id": flow_id,
                "head": str(state.head),
                "head_moved": True,
                "available_from": None
                if state.available_from is None
                else str(state.available_from),
                "segments_updated": state.segments_updated,
                "report_interval": event_report_interval(settings, webhook=is_webhook, row=row),
                "reprocess_from": since,
            },
        )
        if not ev.publish([pending], **self._publish_kwargs()):
            raise WorkerError(502, "EVENT_PUBLISH_FAILED", "The event could not be published")
        logger.info("Source republished", extra={"source_ref": ref, "since": since})
        return {
            "sourceRef": ref,
            "assetId": state.asset_id,
            "head": str(state.head),
            "since": since,
        }

    def check_watchable(self, event: dict[str, Any], settings: Settings) -> dict[str, Any]:
        """Whether a Source may be watched (one ``GET /sources/{id}``)."""
        ref = _source_ref(event)
        client, _ = self.store(settings)
        source = client.get_source(ref)
        if source is None:
            raise WorkerError(404, "SOURCE_NOT_FOUND", "The TAMS Source does not exist")
        refuse_own_source(source, self.deployment)
        return {"sourceRef": ref, "watchable": True}

    def read(self, event: dict[str, Any], settings: Settings) -> dict[str, Any]:
        ref = _source_ref(event)
        client, _ = self.store(settings)
        try:
            topology, _source = probe(client, ref)
        except TopologyUnavailable as exc:
            if exc.missing:
                raise WorkerError(404, "SOURCE_NOT_FOUND", str(exc)) from None
            raise WorkerError(409, str(exc.error.kind), exc.error.message) from None
        result = read_range(
            client,
            topology,
            window=event.get("window"),
            tracks=event.get("tracks"),
            settings=settings,
            now=self._now(),
        )
        logger.info(
            "Range read",
            extra={
                "source_ref": ref,
                "window": result["window"],
                "segments": sum(len(t["segments"]) for t in result["tracks"]),
            },
        )
        return result

    def tick(self) -> dict[str, Any]:
        """Queue the store webhook's ``check`` (webhook mode) and fan out one asynchronous
        ``reconcile`` per watched source."""
        sources = watched_sources(self.table, self.pk)
        if self._lambda is None:
            import boto3

            self._lambda = boto3.client("lambda")
        row = self.hooks.row()
        checked: bool | None = None
        if row is not None and row.state in EFFECTIVE_STATES and not self.hooks.env.queue_url:
            self._lost_environment(row)
        elif webhook_mode(self.hooks.env, row):
            self.mode = "webhook"
            minute = self._now().strftime("%Y-%m-%dT%H:%M")
            checked = True
            try:
                self.hooks.enqueue({"v": 1, "kind": "check"}, dedupe_id("check", minute))
            except Exception as exc:  # noqa: BLE001 — the next tick queues another
                checked = False
                logger.warning("Check enqueue failed", extra={"error_type": type(exc).__name__})
        invoked, failed = 0, []
        for source in sources:
            ref = source_ref_of(source)
            try:
                self._lambda.invoke(
                    FunctionName=self.function_name,
                    InvocationType="Event",
                    Payload=json.dumps(
                        {"action": "reconcile", "sourceRef": ref, "origin": TICK_ORIGIN}
                    ).encode(),
                )
                invoked += 1
            except Exception as exc:  # noqa: BLE001 — one source never stops the others
                logger.warning(
                    "Reconcile invoke failed",
                    extra={"source_ref": ref, "error_type": type(exc).__name__},
                )
                failed.append(ref)
        self.metrics.tick(failed=len(failed))
        return {
            "watched": len(sources),
            "invoked": invoked,
            "failed": failed,
            **({"check": checked} if checked is not None else {}),
        }

    def _lost_environment(self, row: WebhookRow) -> None:
        """A committed subscription while ``HOOKS_QUEUE_URL`` is unset: ``degraded`` with
        ``WEBHOOK_WORKER_UNCONFIGURED``, so the connector never reads as working while it
        polls at the reconciliation interval."""
        self.metrics.webhook_repair("unconfigured")
        logger.warning(
            "webhook_worker_unconfigured",
            extra={"function_name": self.function_name, "webhook_id": row.webhook_id},
        )
        try:
            save_webhook_row(
                self.table,
                self.pk,
                row.with_(
                    state=DEGRADED,
                    last_error={
                        "code": WEBHOOK_WORKER_UNCONFIGURED,
                        "message": "the worker's environment lost its webhook settings",
                    },
                ),
                expected_state=row.state,
            )
        except WebhookRowChanged:
            logger.info("Webhook row changed meanwhile", extra={"webhook_id": row.webhook_id})


# ------------------------------------------------------------ the action table


@dataclass(frozen=True)
class Call:
    """One invocation of an action: the payload, the settings read for it (``None`` for
    an action that needs none) and the request id."""

    event: dict[str, Any]
    settings: Any
    request_id: str


@dataclass(frozen=True)
class Action:
    """One thing the worker can be asked to do: ``run(worker, call)``.

    An action that needs no settings runs before they are read, and its errors are not
    mapped to the store's error shape.
    """

    run: Callable[[Worker, Call], dict[str, Any]]
    needs_settings: bool = True


def _tick(worker: Worker, _call: Call) -> dict[str, Any]:
    return worker.tick()


def _queued(kind: str) -> Callable[[Worker, Call], dict[str, Any]]:
    """An action that only queues ``kind`` on the hooks queue (webhook mode)."""

    def run(worker: Worker, call: Call) -> dict[str, Any]:
        given = call.event.get("requestId")
        return worker.queue_control(
            kind, given if isinstance(given, str) and given else call.request_id
        )

    return run


def _reconcile(worker: Worker, call: Call) -> dict[str, Any]:
    return worker.reconcile(_source_ref(call.event), call.settings)


def _observe(worker: Worker, call: Call) -> dict[str, Any]:
    is_webhook, _row = worker.hooks.mode()
    worker.mode = "webhook" if is_webhook else "poll"
    return worker.register(_source_ref(call.event), call.settings)


def _republish(worker: Worker, call: Call) -> dict[str, Any]:
    return worker.republish(call.event, call.settings, call.request_id)


def _release(worker: Worker, call: Call) -> dict[str, Any]:
    is_webhook, row = worker.hooks.mode()
    return release(
        _source_ref(call.event),
        table=worker.table,
        pk=worker.pk,
        tenant_id=worker.tenant_id,
        connector_id=worker.connector_id,
        mode="webhook" if is_webhook else "poll",
        report_interval=event_report_interval(call.settings, webhook=is_webhook, row=row),
        now=worker._now(),
        **worker._publish_kwargs(),
    )


def _webhook_activate(worker: Worker, call: Call) -> dict[str, Any]:
    watched, states = partition(worker.table, worker.pk)
    return worker.hooks.activate(
        call.event,
        client=worker.webhook_client(call.settings),
        states=[s for ref, s in states.items() if ref in watched],
    )


def _webhook_deactivate(worker: Worker, call: Call) -> dict[str, Any]:
    return worker.hooks.deactivate(
        call.event.get("webhookId"), client=worker.webhook_client(call.settings, bounded=True)
    )


def _list_available_sources(worker: Worker, call: Call) -> dict[str, Any]:
    client, _ = worker.store(call.settings)
    return list_available_sources(
        client,
        query=call.event.get("query"),
        cursor=call.event.get("cursor"),
        limit=call.event.get("limit"),
        ctx=worker.derived_context,
    )


def _check_watchable(worker: Worker, call: Call) -> dict[str, Any]:
    return worker.check_watchable(call.event, call.settings)


def _read_range(worker: Worker, call: Call) -> dict[str, Any]:
    return worker.read(call.event, call.settings)


#: Every action the worker answers, in the order 1.0.0 listed them.
ACTION_TABLE: dict[str, Action] = {
    "tick": Action(_tick, needs_settings=False),
    "reconcile": Action(_reconcile),
    "observe": Action(_observe),
    "republish": Action(_republish),
    "list_available_sources": Action(_list_available_sources),
    "read_range": Action(_read_range),
    "release": Action(_release),
    "check_watchable": Action(_check_watchable),
    "webhook_activate": Action(_webhook_activate),
    "webhook_deactivate": Action(_webhook_deactivate),
    # They only queue a message on the hooks queue, so the change runs in order with
    # every other change to the store webhook.
    "webhook_rotate": Action(_queued("rotate"), needs_settings=False),
    "webhook_pause": Action(_queued("pause"), needs_settings=False),
    "webhook_resume": Action(_queued("resume"), needs_settings=False),
}
ACTIONS = tuple(ACTION_TABLE)


def answer(worker: Worker, event: Any, request_id: str = "") -> dict[str, Any]:
    """The envelope for one invocation, after reporting it (:func:`report`)."""
    started = time.perf_counter()
    begin(worker)
    result = _answer(worker, event, request_id)
    report(worker, event, result, duration_ms=(time.perf_counter() - started) * 1000)
    end(worker)
    return result


def begin(worker: Worker) -> None:
    """Start one invocation's counters: poll mode until it decides otherwise."""
    worker.mode = "poll"
    worker.requests.take()


def end(worker: Worker) -> None:
    """``TamsStoreRequests{Mode}`` for the invocation (never raises)."""
    try:
        worker.metrics.store_requests(worker.mode, worker.requests.take())
    except Exception:  # noqa: BLE001 — reporting never changes the answer
        logger.debug("Could not report the store requests", exc_info=True)


def translate_batch(worker: Worker, event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    """A hooks-queue batch (:mod:`translator`), with its store requests counted."""
    begin(worker)
    result = translator.handle(worker, event, context)
    end(worker)
    return result


def report(worker: Worker, event: Any, result: dict[str, Any], *, duration_ms: float) -> None:
    """Count one answered action and log its invocation line. Never raises."""
    try:
        action = event.get("action") if isinstance(event, dict) else None
        ok = bool(result.get("ok"))
        code = None if ok else str((result.get("error") or {}).get("code") or "")
        body = result.get("result") if ok else None
        skipped = isinstance(body, dict) and bool(body.get("skipped"))
        if action == "read_range":
            worker.metrics.read_range(ok=ok, duration_ms=duration_ms)
        if not ok:
            worker.metrics.store_error(code)
        ref = event.get("sourceRef") if isinstance(event, dict) else None
        if action in SOURCE_ACTIONS and isinstance(ref, str) and ref:
            invocation_line(
                ref,
                origin=_origin(event),
                outcome="failed" if not ok else "skipped" if skipped else _DONE[action],
                code=code or "",
                duration_ms=duration_ms,
            )
    except Exception:  # noqa: BLE001 — reporting never changes the answer
        logger.debug("Could not report the action", exc_info=True)


def _answer(worker: Worker, event: Any, request_id: str = "") -> dict[str, Any]:
    try:
        if not isinstance(event, dict):
            raise invalid("the payload must be an object")
        return {"ok": True, "result": worker.dispatch(event, request_id)}
    except WorkerError as exc:
        return {"ok": False, "error": exc.as_error()}
    except Exception as exc:  # noqa: BLE001 — the caller gets a status, never a stack
        logger.error("Worker action failed", extra={"error_type": type(exc).__name__})
        return {"ok": False, "error": store_error(exc).as_error()}


_WORKER: Worker | None = None


def _worker(context: Any) -> Worker:
    global _WORKER  # noqa: PLW0603 — one worker per container
    if _WORKER is None:
        _WORKER = Worker.from_input(WorkerInput.from_environment(context))
    return _WORKER


def handler(event: Any, context: Any) -> dict[str, Any]:
    if translator.is_sqs_event(event):
        batch = translate_batch(_worker(context), event, context)
        logger.info(
            "Hooks batch finished",
            extra={
                "messages": len(event["Records"]),
                "failures": len(batch["batchItemFailures"]),
            },
        )
        return batch
    action = event.get("action") if isinstance(event, dict) else None
    result = answer(_worker(context), event, str(getattr(context, "aws_request_id", "") or ""))
    logger.info(
        "Worker action finished",
        extra={
            "action": action,
            "ok": result["ok"],
            **({"code": result["error"]["code"]} if not result["ok"] else {}),
        },
    )
    return result
