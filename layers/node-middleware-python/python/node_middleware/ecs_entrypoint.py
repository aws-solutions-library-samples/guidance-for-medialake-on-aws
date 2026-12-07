"""ECS Fargate runtime adapter for pipeline nodes (Tier 2).

Runs one node execution inside an ECS Fargate task and signals the result
back to Step Functions over the task-token callback protocol. This is the
container-side half of the ``ecs_fargate`` execution pattern; the
Lambda-side half is the ``ecs_dispatcher`` pipelines worker that called
``ecs:RunTask`` and handed this process its dispatch context.

**The adapter reuses ``@node_handler`` unchanged.** A node built for this
tier ships the exact same ``src/handler.py`` (``@node_handler def handler``)
that a Lambda node ships. The adapter reconstructs the Lambda-style event
(``{"context": {...}, "taskToken": "..."}``), invokes the decorated handler
on the **main thread** (so the decorator's SIGALRM timeout guard works when
a deadline is configured), and translates the decorator's contract into the
Step Functions callback API:

* the decorator's success return (``{payload_uri, status, correlation_id}``)
  becomes ``SendTaskSuccess(output=...)`` — the exact shape the ASL
  generator's task-token ``ResultSelector`` reads off the root;
* the decorator's class-named contract error (``NodeTransientError`` …)
  becomes ``SendTaskFailure(error=<class name>)`` — the exact string the
  ASL ``Retry``/``Catch`` ``ErrorEquals`` blocks match, so retry semantics
  are identical to a Lambda node raising the same class.

**Why the event travels via S3, not container overrides.** ECS caps the
whole ``RunTask`` override document at 8 KiB; a node's context block
(config, input_sources, aliases, subject_assets) routinely exceeds that.
The dispatcher therefore writes the full event to
``{execution_prefix}nodes/{instance_id}/dispatch.json`` and passes only its
URI in ``NODE_DISPATCH_URI``. ``NODE_EVENT_JSON`` exists as an inline
fallback for tests and local runs.

**Why the heartbeat can kill the process.** The heartbeat thread is not
just a keep-alive: ``SendTaskHeartbeat`` is the only channel through which
this task learns that its Step Functions state no longer exists — state
timeout (``States.Timeout``), heartbeat timeout, or the whole execution
being aborted. When SFN answers ``TaskTimedOut`` / ``InvalidToken`` there
is nobody left to receive a result, so continuing to transcode is pure
spend. The thread calls ``os._exit`` — this process is PID 1 in the
container, so exiting tears down ffmpeg and every other child with it.

Environment contract (set by the dispatcher via container overrides, or by
the task definition):

===========================================  =================================
``NODE_DISPATCH_URI``                        s3:// URI of dispatch.json (the
                                             full event). Required unless
                                             ``NODE_EVENT_JSON`` is set.
``NODE_EVENT_JSON``                          Inline event JSON. Wins over the
                                             URI when both are set.
``NODE_HANDLER``                             ``module.function`` to invoke,
                                             default ``handler.handler`` —
                                             the same spec Lambda's CMD uses.
``NODE_TIMEOUT_SECONDS``                     Optional soft deadline. When set,
                                             the fake context reports a real
                                             remaining-time budget and the
                                             decorator's SIGALRM guard raises
                                             ``NodeTimeoutError`` before the
                                             SFN state times out, so the
                                             failure is classified instead of
                                             a bare ``States.Timeout``.
``NODE_HEARTBEAT_INTERVAL_SECONDS``          Heartbeat cadence, default 60.
``AWS_LAMBDA_LOG_GROUP_NAME`` / ``..._STREAM_NAME``
                                             Set in the task definition so
                                             lineage events carry real log
                                             coordinates (the middleware
                                             prefers these env vars over the
                                             context object by design).
===========================================  =================================

Exit codes: ``0`` when a result was delivered to SFN; ``EX_SOFTWARE`` (70)
when the node failed (raised, or returned ``status="failed"``, which the
decorator raises as ``NodePermanentError``) and the failure was delivered; ``EX_UNAVAILABLE`` (69) when the
adapter could not even signal SFN; ``EX_CONFIG`` (78) for a broken
environment contract.
"""

from __future__ import annotations

import importlib
import json
import logging
import os
import signal
import sys
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any, NamedTuple

logger = logging.getLogger(__name__)

__all__ = [
    "EcsAdapterError",
    "EcsTaskContext",
    "HeartbeatThread",
    "TaskTelemetry",
    "apply_task_telemetry",
    "load_event",
    "main",
    "read_task_telemetry",
    "resolve_handler",
    "run",
]

#: SendTaskFailure field limits (Step Functions API).
_SFN_ERROR_MAX_LEN = 256
_SFN_CAUSE_MAX_LEN = 32768

#: Exit codes (sysexits.h conventions — meaningful in ECS stopped-task views).
EXIT_OK = 0
EXIT_NODE_FAILED = 70  # EX_SOFTWARE: node raised; failure delivered to SFN
EXIT_SIGNAL_LOST = 69  # EX_UNAVAILABLE: could not deliver any result to SFN
EXIT_BAD_CONTRACT = 78  # EX_CONFIG: env/dispatch contract broken

_DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 60

#: Task-metadata reads are on-host (169.254.170.2) and only enrich telemetry,
#: so the timeout is short: a slow agent must not delay the node's real work.
_METADATA_TIMEOUT_SECONDS = 2.0

#: SFN error codes that mean "the waiting state is gone" — the task token can
#: never be redeemed, so the only correct move is to stop burning compute.
_TOKEN_DEAD_ERRORS = frozenset({"TaskTimedOut", "InvalidToken", "TaskDoesNotExist"})


class EcsAdapterError(RuntimeError):
    """Raised when the adapter's own environment contract is broken.

    Deliberately NOT a node contract error: a missing dispatch URI or an
    unloadable handler is a platform wiring bug, and surfacing it as e.g.
    ``NodePermanentError`` would make it look like the node's fault in the
    execution journal.
    """


# ---------------------------------------------------------------------------
# Task self-identification (ECS task metadata endpoint)
# ---------------------------------------------------------------------------


#: Fields the adapter can learn about itself from the task metadata endpoint.
class TaskTelemetry(NamedTuple):
    """Where this task's logs live, and what this task is called.

    Empty strings mean "could not determine" — every consumer treats that as
    the honest unknown rather than substituting a guess.
    """

    log_group: str
    log_stream: str
    task_id: str


def read_task_telemetry(*, environ: Any = None, opener: Any = None) -> TaskTelemetry:
    """Discover this task's log coordinates and id from the ECS metadata endpoint.

    **Why this exists.** The task definition can pin the log *group* (the
    provisioner bakes it in as ``AWS_LAMBDA_LOG_GROUP_NAME``) but not the log
    *stream*: the stream name embeds the task id, which does not exist until
    the task is started. Without a stream, the step-logs API can only run a
    ``FilterLogEvents`` scan over the whole shared node log group, bounded by
    a time window and the ``node_run_id`` filter pattern — correct, but it
    degrades as total container log volume grows. Reading the stream here and
    reporting it on the NodeRun events restores the targeted single-stream
    read that a Lambda node gets for free.

    **Why the endpoint rather than string-building.** The awslogs driver's
    stream name is ``{prefix}/{container}/{task-id}``, but the prefix is a
    task-definition detail and the exact join is the agent's business. The v4
    metadata response hands back the *resolved* ``LogOptions`` the driver is
    actually using, so there is no format to guess wrong and no drift if the
    provisioner's stream prefix ever changes.

    **Never raises.** Telemetry enrichment must not be able to fail a node
    run: any error (endpoint unset outside ECS, connection refused, malformed
    JSON, missing keys) yields empty strings, and the caller keeps whatever
    the task definition already supplied.
    """
    env = environ if environ is not None else os.environ
    base = str(env.get("ECS_CONTAINER_METADATA_URI_V4") or "").rstrip("/")
    if not base:
        # Not running under an ECS agent that exposes v4 metadata (local run,
        # unit test, or a task launched on an older agent).
        return TaskTelemetry("", "", "")

    try:
        if opener is None:
            import urllib.request

            opener = urllib.request.urlopen
        with opener(base, timeout=_METADATA_TIMEOUT_SECONDS) as response:
            document = json.loads(response.read())
        if not isinstance(document, dict):
            return TaskTelemetry("", "", "")
        log_options = document.get("LogOptions")
        log_options = log_options if isinstance(log_options, dict) else {}
        labels = document.get("Labels")
        labels = labels if isinstance(labels, dict) else {}
        task_arn = str(labels.get("com.amazonaws.ecs.task-arn") or "")
        # arn:aws:ecs:{region}:{acct}:task/{cluster}/{task-id} — the id is the
        # last segment and is what the ECS console, StopTask and the awslogs
        # stream name all key on.
        task_id = task_arn.rpartition("/")[2]
        return TaskTelemetry(
            log_group=str(log_options.get("awslogs-group") or ""),
            log_stream=str(log_options.get("awslogs-stream") or ""),
            task_id=task_id,
        )
    except Exception:
        logger.debug("ECS task metadata unavailable; log stream will be unset", exc_info=True)
        return TaskTelemetry("", "", "")


def apply_task_telemetry(telemetry: TaskTelemetry, env: Any) -> None:
    """Publish discovered log coordinates into the env the middleware reads.

    ``decorator.resolve_log_location`` prefers ``AWS_LAMBDA_LOG_GROUP_NAME`` /
    ``AWS_LAMBDA_LOG_STREAM_NAME`` over the context object, and documents that
    those vars are "settable by non-Lambda runtimes". Setting them *before* the
    handler runs is therefore all it takes for both NodeRun events to carry the
    real stream.

    A value already present in the environment wins: the task definition's
    pinned group is the operator's explicit choice, and this function only
    fills gaps.
    """
    if telemetry.log_group and not env.get("AWS_LAMBDA_LOG_GROUP_NAME"):
        env["AWS_LAMBDA_LOG_GROUP_NAME"] = telemetry.log_group
    if telemetry.log_stream and not env.get("AWS_LAMBDA_LOG_STREAM_NAME"):
        env["AWS_LAMBDA_LOG_STREAM_NAME"] = telemetry.log_stream


# ---------------------------------------------------------------------------
# Event loading
# ---------------------------------------------------------------------------


def _parse_s3_uri(uri: str) -> tuple[str, str]:
    from medialake_node_core import parse_s3_uri

    return parse_s3_uri(uri)


def load_event(*, s3_client: Any = None, environ: Any = None) -> dict[str, Any]:
    """Load the SFN event this task must execute.

    ``NODE_EVENT_JSON`` (inline) wins over ``NODE_DISPATCH_URI`` (S3) so
    tests and local runs never need a bucket. The S3 path is the production
    one — see the module docstring for why overrides cannot carry the event.
    """
    env = environ if environ is not None else os.environ
    inline = env.get("NODE_EVENT_JSON", "")
    if inline:
        try:
            event = json.loads(inline)
        except json.JSONDecodeError as exc:
            raise EcsAdapterError(f"NODE_EVENT_JSON is not valid JSON: {exc}") from exc
        if not isinstance(event, dict):
            raise EcsAdapterError("NODE_EVENT_JSON must decode to a JSON object")
        return event

    dispatch_uri = env.get("NODE_DISPATCH_URI", "")
    if not dispatch_uri:
        raise EcsAdapterError(
            "Neither NODE_EVENT_JSON nor NODE_DISPATCH_URI is set; the dispatcher "
            "must pass one of them in the container overrides."
        )
    bucket, key = _parse_s3_uri(dispatch_uri)
    if s3_client is None:
        import boto3

        s3_client = boto3.client("s3")
    body = s3_client.get_object(Bucket=bucket, Key=key)["Body"].read()
    try:
        event = json.loads(body)
    except json.JSONDecodeError as exc:
        raise EcsAdapterError(f"dispatch.json at {dispatch_uri} is not valid JSON: {exc}") from exc
    if not isinstance(event, dict):
        raise EcsAdapterError(f"dispatch.json at {dispatch_uri} must be a JSON object")
    return event


def resolve_handler(spec: str) -> Callable[..., Any]:
    """Import ``module.function`` — the same spec shape as Lambda's CMD.

    The node's ``src/`` is copied to the image working directory (mirroring
    ``${LAMBDA_TASK_ROOT}``), so ``handler.handler`` resolves the decorated
    entrypoint exactly as the Lambda Runtime Interface Client would.
    """
    module_name, _, func_name = spec.rpartition(".")
    if not module_name or not func_name:
        raise EcsAdapterError(f"NODE_HANDLER must be 'module.function', got {spec!r}")
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        raise EcsAdapterError(f"Cannot import handler module {module_name!r}: {exc}") from exc
    func = getattr(module, func_name, None)
    if not callable(func):
        raise EcsAdapterError(f"{spec!r} does not resolve to a callable")
    return func


# ---------------------------------------------------------------------------
# Fake Lambda context
# ---------------------------------------------------------------------------


class EcsTaskContext:
    """The four-attribute Lambda-context stand-in the middleware reads.

    ``aws_request_id`` seeds the middleware's request identity; log group and
    stream default to the ``AWS_LAMBDA_LOG_*`` env vars, which the middleware
    itself prefers anyway (``resolve_log_location`` documents that those env
    vars are "settable by non-Lambda runtimes (ECS/Fargate task definitions)").

    ``request_id`` should be the **ECS task id** when it is discoverable. It
    lands on the step row as ``lambda_request_id``, i.e. the one identifier an
    operator is offered to correlate a step with its runtime. A random UUID
    satisfies the field's type while correlating with nothing — worse than
    empty, because it looks actionable. The task id, by contrast, is the same
    string the ECS console, ``StopTask``, the stopped-task reason and the
    awslogs stream name all key on. It falls back to a UUID only when the
    metadata endpoint is unavailable, which keeps the field non-empty for
    local runs and preserves the previous behaviour exactly.

    ``get_remaining_time_in_millis`` is only meaningful when a deadline was
    configured; without one it returns ``None`` and the decorator's SIGALRM
    guard stays disarmed — a Fargate task has no platform-imposed wall clock,
    so a fabricated default budget would only introduce spurious timeouts.
    """

    def __init__(
        self,
        timeout_seconds: float | None = None,
        *,
        request_id: str = "",
    ) -> None:
        self.aws_request_id = request_id or str(uuid.uuid4())
        self.log_group_name = os.environ.get("AWS_LAMBDA_LOG_GROUP_NAME", "")
        self.log_stream_name = os.environ.get("AWS_LAMBDA_LOG_STREAM_NAME", "")
        self._deadline_monotonic: float | None = None
        if timeout_seconds is not None and timeout_seconds > 0:
            self._deadline_monotonic = time.monotonic() + timeout_seconds

    def get_remaining_time_in_millis(self) -> int | None:
        if self._deadline_monotonic is None:
            return None
        return max(0, int((self._deadline_monotonic - time.monotonic()) * 1000))


# ---------------------------------------------------------------------------
# Heartbeat
# ---------------------------------------------------------------------------


class HeartbeatThread(threading.Thread):
    """Daemon thread pumping ``SendTaskHeartbeat`` until stopped.

    Transient heartbeat failures are logged and retried on the next tick —
    a network blip must not kill an hours-long transcode. A **dead token**
    (``TaskTimedOut`` / ``InvalidToken`` / ``TaskDoesNotExist``) is
    different: the waiting state is gone and no result can ever be
    delivered, so the thread invokes ``on_token_dead`` (default
    ``os._exit(EXIT_SIGNAL_LOST)`` — this process is PID 1, so the whole
    container and its ffmpeg children stop with it).
    """

    def __init__(
        self,
        *,
        task_token: str,
        sfn_client: Any,
        interval_seconds: float = _DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
        on_token_dead: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(name="sfn-heartbeat", daemon=True)
        self._task_token = task_token
        self._sfn = sfn_client
        # No floor here — tests drive sub-second intervals. run() clamps the
        # env-supplied production value to >= 1s before constructing us.
        self._interval = float(interval_seconds)
        self._stop_event = threading.Event()
        self._on_token_dead = on_token_dead or (lambda: os._exit(EXIT_SIGNAL_LOST))

    def stop(self) -> None:
        """Stop heartbeating (called before the final SendTaskSuccess/Failure)."""
        self._stop_event.set()

    def run(self) -> None:
        while not self._stop_event.wait(self._interval):
            try:
                self._sfn.send_task_heartbeat(taskToken=self._task_token)
            except Exception as exc:
                code = _client_error_code(exc)
                if code in _TOKEN_DEAD_ERRORS:
                    logger.error(
                        "Step Functions reports the task token is dead (%s); "
                        "stopping the container — no result can be delivered.",
                        code,
                    )
                    self._on_token_dead()
                    return
                logger.warning("SendTaskHeartbeat failed transiently (%s); will retry.", exc)


def _client_error_code(exc: Exception) -> str:
    """The botocore error code of ``exc``, or its class name."""
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        return str(response.get("Error", {}).get("Code", "")) or type(exc).__name__
    return type(exc).__name__


# ---------------------------------------------------------------------------
# Result delivery
# ---------------------------------------------------------------------------


def _send_success(sfn_client: Any, task_token: str, result: dict[str, Any]) -> None:
    sfn_client.send_task_success(taskToken=task_token, output=json.dumps(result))


def _send_failure(sfn_client: Any, task_token: str, error: str, cause: str) -> None:
    sfn_client.send_task_failure(
        taskToken=task_token,
        error=(error or "NodeExecutionError")[:_SFN_ERROR_MAX_LEN],
        cause=(cause or "")[:_SFN_CAUSE_MAX_LEN],
    )


# ---------------------------------------------------------------------------
# Main flow
# ---------------------------------------------------------------------------


def run(
    *,
    event: dict[str, Any] | None = None,
    handler: Callable[..., Any] | None = None,
    sfn_client: Any = None,
    s3_client: Any = None,
    environ: Any = None,
    install_sigterm_handler: bool = True,
) -> int:
    """Execute one node run and deliver its result to Step Functions.

    All collaborators are injectable for tests; production ``main()`` calls
    this with everything defaulted. Returns the process exit code.
    """
    env = environ if environ is not None else os.environ

    try:
        if event is None:
            event = load_event(s3_client=s3_client, environ=env)
        # The token arrives in the container override, NOT in the persisted
        # dispatch.json — it is a capability that can forge this step's outcome,
        # so the dispatcher deliberately keeps it out of anything written to S3.
        # The event is still accepted as a fallback so an inline NODE_EVENT_JSON
        # run (tests, local invocation) needs no second variable.
        task_token = str(env.get("NODE_TASK_TOKEN") or "") or str(event.get("taskToken") or "")
        if not task_token:
            raise EcsAdapterError(
                "No taskToken in NODE_TASK_TOKEN or the dispatch event; an "
                "ecs_fargate node is only ever invoked under .waitForTaskToken "
                "and cannot report without one."
            )
        if handler is None:
            handler = resolve_handler(env.get("NODE_HANDLER", "handler.handler"))
    except EcsAdapterError:
        logger.exception("ECS node adapter contract violation")
        return EXIT_BAD_CONTRACT

    if sfn_client is None:
        import boto3

        sfn_client = boto3.client("stepfunctions")

    timeout_raw = env.get("NODE_TIMEOUT_SECONDS", "")
    timeout_seconds: float | None = None
    if timeout_raw:
        try:
            timeout_seconds = float(timeout_raw)
        except ValueError:
            logger.warning("Ignoring non-numeric NODE_TIMEOUT_SECONDS=%r", timeout_raw)

    # Learn where this task's logs actually live BEFORE the handler runs: the
    # decorator resolves log coordinates once, on entry, and reports them on
    # NodeRunStarted as well as NodeRunCompleted. Discovering the stream after
    # the fact would leave the step row without it.
    telemetry = read_task_telemetry(environ=env)
    apply_task_telemetry(telemetry, env)
    fake_context = EcsTaskContext(
        timeout_seconds=timeout_seconds,
        request_id=telemetry.task_id,
    )

    try:
        heartbeat_interval = float(env.get("NODE_HEARTBEAT_INTERVAL_SECONDS") or 0)
    except ValueError:
        heartbeat_interval = 0.0
    if heartbeat_interval <= 0:
        heartbeat_interval = _DEFAULT_HEARTBEAT_INTERVAL_SECONDS
    heartbeat = HeartbeatThread(
        task_token=task_token,
        sfn_client=sfn_client,
        interval_seconds=max(1.0, heartbeat_interval),
    )
    heartbeat.start()

    if install_sigterm_handler:
        # ECS StopTask delivers SIGTERM with a grace period. Report the stop
        # as a RETRYABLE failure (NodeTransientError is in the retryable set)
        # so Step Functions re-runs the node instead of failing the pipeline
        # over an infrastructure event (deployment, capacity rebalance).
        def _on_sigterm(_signum: int, _frame: Any) -> None:
            heartbeat.stop()
            try:
                _send_failure(
                    sfn_client,
                    task_token,
                    "NodeTransientError",
                    "ECS task received SIGTERM (task stopped) before the node finished.",
                )
            finally:
                os._exit(EXIT_NODE_FAILED)

        signal.signal(signal.SIGTERM, _on_sigterm)

    try:
        # Main thread on purpose: the decorator's SIGALRM timeout guard can
        # only arm here, and POSIX delivers the signal to the main thread.
        result = handler(event, fake_context)
    except BaseException as exc:
        heartbeat.stop()
        error_name = type(exc).__name__
        try:
            _send_failure(sfn_client, task_token, error_name, str(exc))
        except Exception:
            logger.exception("Could not deliver SendTaskFailure(%s)", error_name)
            return EXIT_SIGNAL_LOST
        logger.error("Node failed with %s; failure delivered to Step Functions.", error_name)
        return EXIT_NODE_FAILED

    heartbeat.stop()
    if not isinstance(result, dict):
        # The decorator always returns a dict; a bare function slipped in.
        try:
            _send_failure(
                sfn_client,
                task_token,
                "NodeContractError",
                f"Handler returned {type(result).__name__}, expected the "
                "@node_handler response dict.",
            )
        except Exception:
            logger.exception("Could not deliver contract-violation SendTaskFailure")
            return EXIT_SIGNAL_LOST
        return EXIT_NODE_FAILED

    try:
        _send_success(sfn_client, task_token, result)
    except Exception as exc:
        code = _client_error_code(exc)
        logger.exception("Could not deliver SendTaskSuccess (%s)", code)
        return EXIT_SIGNAL_LOST
    logger.info(
        "Node run delivered to Step Functions",
        extra={"status": result.get("status"), "payload_uri": result.get("payload_uri")},
    )
    return EXIT_OK


def main() -> None:
    """Console entrypoint: ``python -m node_middleware.ecs_entrypoint``."""
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    sys.exit(run())


if __name__ == "__main__":
    main()
