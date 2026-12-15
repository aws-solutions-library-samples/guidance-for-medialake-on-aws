"""``deploy_model`` worker entry point.

The worker is a driver dispatcher (:mod:`.dispatcher`): it owns locks, deadlines and
status transitions, and reaches AWS only through the runtime table, the registry's
driver and the audit/metrics ports. Three event shapes reach it (:mod:`.events`):

* the internal command ``{"action": install|upgrade|remove|uninstall|delete_version|retry,
  "installationId", "deploymentId"?, "idempotencyKey"?, "toVersion"?}``;
* ``aws.sagemaker`` ``SageMaker Endpoint State Change`` from the ``modelctl-endpoint-state``
  rule, mapped to its Deployment through ``endpoint-index``;
* ``{"action": "reconcile"}`` from the 15-minute ``modelctl-reconcile`` schedule
  (:mod:`.reconcile`).

A Lambda Deployment has no state-change event, and no Deployment has one when its drain
bound passes, so after a command leaves one ``provisioning`` (Lambda) or ``draining`` (any
driver) the worker follows it up itself (:func:`_follow_up_lambda`): it observes it every
few seconds while the invocation has time, then sends itself an ``observe`` command to
carry on. Without this, a function Active within two minutes stayed "installing", and an
uninstall stayed "removing" past its drain, until the next 15-minute reconcile (post-deploy
QA, 2026-11-19).

Anything else is refused loudly. A command that finds the Model locked raises, so the
asynchronous invocation is retried; an event or reconcile item that does is skipped and
the next reconcile run picks it up.

The package uses relative imports only, so the Lambda bundle root is the ``runtime``
package (handler ``runtime.workers.deploy_model.handler.handler``), like ``modelctl-api``.
"""

from __future__ import annotations

import os
import time
from collections.abc import Collection, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger
from aws_lambda_powertools.utilities.typing import LambdaContext

from ...driver_registry import DriverEntry, DriverRegistry, can_install, load_registry
from ...drivers.base import Location, RuntimeDriver
from ...drivers.registry_dispatch import import_control_adapter
from ...errors import ErrorCode, StateError
from ...infra.error_rates import CloudWatchErrorRates
from ...infra.instance_offering import PriceListPricing
from ...infra.remote_drivers import LocationWorkerDrivers
from ...infra.runtime_table import RuntimeTable
from ...infra.worker_invoker import LambdaWorkerInvoker
from ...state.entities import HOME_LOCATION_ID
from .dispatcher import Dispatcher, DriverResolver
from .events import (
    DeployCommand,
    EndpointStateChangeDetail,
    EndpointStateChangeEvent,
    ReconcileEvent,
    parse_event,
)
from .ports import (
    ACTOR_DEPLOY,
    EventBridgeAuditSink,
    NoopArtifactStore,
    PowertoolsMetricsSink,
)
from .reconcile import Reconciler

__all__ = [
    "DeployCommand",
    "EndpointStateChangeDetail",
    "EndpointStateChangeEvent",
    "LOCK_MAX_WAIT_SECONDS",
    "LOCK_POLL_SECONDS",
    "LOCK_WAIT_MARGIN_MS",
    "ModelLockedRetry",
    "ReconcileEvent",
    "build_runtime",
    "handler",
    "installable_drivers",
    "parse_event",
    "registry_resolver",
]

logger = Logger()


class ENV:
    TABLE = "MODELS_RUNTIME_TABLE_NAME"
    EXPERIMENTAL_DRIVERS = "MODELS_RUNTIME_EXPERIMENTAL_DRIVERS"
    ARTIFACTS_BUCKET = "MODELCTL_ARTIFACTS_BUCKET"
    RESOURCE_PREFIX = "RESOURCE_PREFIX"
    ENVIRONMENT = "ENVIRONMENT"
    REGION = "AWS_REGION"
    #: The home location worker: Deployments outside home run their drivers through it.
    LOCATIONS_FUNCTION = "MODELCTL_LOCATIONS_FUNCTION"


class ModelLockedRetry(RuntimeError):  # noqa: N818 — reads as the condition it reports
    """A command found the Model locked for its whole wait; raising makes the async
    invocation retry. Reconcile's resume steps finish a command whose retries run out."""


#: Seconds between attempts while another dispatch holds the Model lock.
LOCK_POLL_SECONDS = 5
#: Time kept back for the command's own work after the last attempt.
LOCK_WAIT_MARGIN_MS = 120_000
#: The longest one invocation waits for a lock, whatever time it has left.
LOCK_MAX_WAIT_SECONDS = 120


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


#: The driver whose Deployments have no state-change event to wake the worker while they
#: provision.
FOLLOW_UP_DRIVERS = frozenset({"lambda-container"})
#: Seconds between observations of a Deployment the worker is following up.
FOLLOW_UP_POLL_SECONDS = 15
#: Time kept back at the end of an invocation for the hand-off to the next one.
FOLLOW_UP_MARGIN_MS = 60_000
#: Self-sent ``observe`` commands per Deployment; each covers up to one invocation's time
#: (five minutes), so the chain outlasts a slow image optimisation or a 15-minute drain.
#: The provisioning deadline still fails a Deployment that never becomes Active, and
#: reconcile remains the backstop if a hand-off is lost.
FOLLOW_UP_MAX_ATTEMPTS = 6
_FOLLOW_UP_ACTIONS = frozenset({"install", "upgrade", "retry", "remove", "uninstall", "observe"})


def _invoke_self(context: LambdaContext, payload: dict[str, Any]) -> None:
    """Send ``payload`` to this function asynchronously (the API's own hand-off adapter)."""
    LambdaWorkerInvoker(context.invoked_function_arn).invoke(payload)


def _followed(dispatcher: Any, iid: str, outcome: Any) -> dict[str, Any]:
    """The Deployments of this outcome the worker should follow up, with their drain bound.

    * ``provisioning`` on a Lambda driver: nothing else wakes the worker when it is Active.
    * ``draining`` on any driver: in-flight work ends at its deadline, and nothing wakes
      the worker then either; removal (and an uninstall's last step) waited for reconcile.

    The value is the drain deadline (a datetime) or ``None`` for a provisioning Deployment.
    """
    wanted = {
        did: st for did, st in outcome.deployments.items() if st in ("provisioning", "draining")
    }
    if not wanted:
        return {}
    out: dict[str, Any] = {}
    for d in dispatcher.table.read_model(iid).deployments:
        st = wanted.get(d.deployment_id)
        if st == "provisioning" and d.driver_id in FOLLOW_UP_DRIVERS:
            out[d.deployment_id] = None
        elif st == "draining":
            out[d.deployment_id] = d.deadline_at
    return out


def _follow_up_lambda(
    dispatcher: Any, parsed: DeployCommand, outcome: Any, context: LambdaContext
) -> None:
    """Follow this command's provisioning Lambda and draining Deployments until they move on.

    Observes them every few seconds while this invocation has time (a draining one too, so
    an idle endpoint is removed before its drain bound); anything still waiting is handed
    to a fresh invocation as an ``observe`` command. Best effort: a failure here is logged and left to the
    reconcile schedule.
    """
    if outcome.status != "ok" or outcome.action not in _FOLLOW_UP_ACTIONS:
        return
    iid = outcome.installation_id
    if not iid or not outcome.deployments:
        return
    try:
        pending = _followed(dispatcher, iid, outcome)
        while pending:
            if context.get_remaining_time_in_millis() - FOLLOW_UP_POLL_SECONDS * 1000 < (
                FOLLOW_UP_MARGIN_MS
            ):
                break
            _sleep(FOLLOW_UP_POLL_SECONDS)
            for did in sorted(pending):
                # A draining Deployment is observed every round too: the driver reports an
                # idle endpoint (nothing queued or running) well before the drain bound.
                try:
                    status = dispatcher.observe_deployment(iid, did, actor=ACTOR_DEPLOY)
                except StateError as exc:
                    if exc.code == ErrorCode.MODEL_LOCKED:
                        continue  # another dispatch is acting on it; look again next round
                    if exc.code == ErrorCode.NOT_FOUND:
                        status = "removed"  # the uninstall finished and its rows are gone
                    else:
                        raise
                if status not in ("provisioning", "draining"):
                    pending.pop(did)
                    logger.info("deployment moved on", extra={"deployment": did, "status": status})
        attempt = (parsed.attempt or 0) + 1 if parsed.action == "observe" else 1
        for did in sorted(pending):
            if attempt > FOLLOW_UP_MAX_ATTEMPTS:
                logger.info("follow-up chain ended; reconcile continues", extra={"deployment": did})
                continue
            _invoke_self(
                context,
                {
                    "action": "observe",
                    "installationId": iid,
                    "deploymentId": did,
                    "attempt": attempt,
                },
            )
    except Exception:  # noqa: BLE001 — never fail the command that already succeeded
        logger.exception("deployment follow-up failed; the reconcile schedule will observe it")


def _dispatch_waiting_for_lock(dispatcher: Any, parsed: Any, context: LambdaContext) -> Any:
    """Run the command; while the Model is locked, poll for it within the invocation's time.

    A lock is held for the length of one dispatch, usually seconds. Raising at once for
    Lambda's async retry logged an ERROR per contention and dropped the command after two
    retries (found in release testing).
    """
    waited = 0
    while True:
        outcome = dispatcher.handle_command(parsed)
        locked = outcome.status == "skipped" and outcome.error_code == ErrorCode.MODEL_LOCKED.value
        if not locked:
            return outcome
        remaining = int(context.get_remaining_time_in_millis())
        out_of_time = remaining - LOCK_POLL_SECONDS * 1000 < LOCK_WAIT_MARGIN_MS
        if out_of_time or waited >= LOCK_MAX_WAIT_SECONDS:
            raise ModelLockedRetry(f"installation {parsed.installation_id} is locked; retry")
        logger.info(
            "model locked; waiting",
            extra={"installation_id": parsed.installation_id, "remaining_ms": remaining},
        )
        _sleep(LOCK_POLL_SECONDS)
        waited += LOCK_POLL_SECONDS


def registry_resolver(registry: DriverRegistry, *, experimental: Collection[str]) -> DriverResolver:
    """``(driverId, driverVersion)`` → the exact registry entry and one driver instance."""
    cache: dict[tuple[str, str], tuple[DriverEntry, RuntimeDriver]] = {}

    def resolve(driver_id: str, driver_version: str) -> tuple[DriverEntry, RuntimeDriver]:
        key = (driver_id, driver_version)
        if key not in cache:
            entry = registry.resolve(driver_id, driver_version)  # exact version
            cls = import_control_adapter(entry)
            cache[key] = (entry, cls(experimental_drivers=tuple(experimental)))  # type: ignore[call-arg]
        return cache[key]

    return resolve


def installable_drivers(
    registry: DriverRegistry,
    resolve: DriverResolver,
    *,
    environment: str,
    experimental: Collection[str],
) -> Iterable[tuple[DriverEntry, RuntimeDriver]]:
    """The newest installable version of every registry driver (orphan listing)."""
    for driver_id in sorted(registry.driver_ids):
        entry = registry.versions(driver_id)[-1]
        if can_install(entry, environment, experimental):
            yield resolve(entry.id, entry.version)


def build_runtime(environ: Mapping[str, str] | None = None) -> tuple[Dispatcher, Reconciler]:
    """The production dispatcher and reconciler, from the worker's environment."""
    env = os.environ if environ is None else environ
    experimental = tuple(
        d.strip() for d in env.get(ENV.EXPERIMENTAL_DRIVERS, "").split(",") if d.strip()
    )
    registry = load_registry()
    resolve = registry_resolver(registry, experimental=experimental)
    location = Location(
        location_id=HOME_LOCATION_ID,
        region=env[ENV.REGION],
        resource_prefix=env[ENV.RESOURCE_PREFIX],
        environment=env[ENV.ENVIRONMENT],
    )
    dispatcher = Dispatcher(
        table=RuntimeTable(env[ENV.TABLE]),
        resolve_driver=resolve,
        location=location,
        audit=EventBridgeAuditSink(),
        metrics=PowertoolsMetricsSink(),
        artifact_store=NoopArtifactStore(),
        clock=lambda: datetime.now(UTC),
        experimental_drivers=experimental,
        artifacts_bucket=env.get(ENV.ARTIFACTS_BUCKET) or None,
        remote=(
            LocationWorkerDrivers(
                function_name=env[ENV.LOCATIONS_FUNCTION],
                prefix=env[ENV.RESOURCE_PREFIX],
                environment=env[ENV.ENVIRONMENT],
            )
            if env.get(ENV.LOCATIONS_FUNCTION)
            else None
        ),
        error_rates=CloudWatchErrorRates(region=env[ENV.REGION]),
        transfer_rates=PriceListPricing(env[ENV.REGION]),
    )
    reconciler = Reconciler(
        dispatcher,
        orphan_drivers=lambda: installable_drivers(
            registry, resolve, environment=location.environment, experimental=experimental
        ),
    )
    return dispatcher, reconciler


@logger.inject_lambda_context(log_event=False)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Validate the event, dispatch it, and return what was done."""
    parsed = parse_event(event)
    dispatcher, reconciler = build_runtime()
    if isinstance(parsed, ReconcileEvent):
        return reconciler.run().as_dict()
    if isinstance(parsed, EndpointStateChangeEvent):
        outcome = dispatcher.handle_endpoint_event(parsed)
    else:
        outcome = _dispatch_waiting_for_lock(dispatcher, parsed, context)
        _follow_up_lambda(dispatcher, parsed, outcome, context)
    dispatcher.metrics.flush()
    # Nested: an outcome's "message" key would collide with the LogRecord's own
    # attribute and raise KeyError after the work was done (found in release testing).
    logger.info("deploy_model dispatched", extra={"outcome": outcome.as_dict()})
    return outcome.as_dict()
