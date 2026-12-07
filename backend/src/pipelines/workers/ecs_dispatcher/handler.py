"""ECS Fargate / AWS Batch node dispatcher.

The Lambda half of the ``ecs_fargate`` execution pattern — and, since the GPU
tier landed, of ``aws_batch`` too: the compiled state is identical for both and
carries ``context.compute = "aws_batch"`` when the node's catalog pattern is
Batch. This function then calls ``batch:SubmitJob`` against the GPU job queue
instead of ``ecs:RunTask``; everything else (dispatch.json, token in the
container env, double-dispatch guard, family naming) is shared. Step Functions
invokes this function with ``lambda:invoke.waitForTaskToken`` — the same
Payload a Lambda node would receive plus the injected ``taskToken`` — and
this function's sole job is to start the node's Fargate task and return.
The state then parks on the token until the container's runtime adapter
(``node_middleware.ecs_entrypoint``) calls ``SendTaskSuccess`` /
``SendTaskFailure``, so the node's wall clock is bounded by the state's
``TimeoutSeconds`` (hours), not by any Lambda limit.

Three deliberate design points:

1. **The event travels via S3, not container overrides.** ECS caps the whole
   ``RunTask`` override document at 8 KiB and a node context (config,
   input_sources, aliases) routinely exceeds it. The full event is written to
   ``{execution_prefix}nodes/{instance_id}/dispatch.json`` — inside the
   execution prefix, so it doubles as step evidence and expires with the
   90-day execution lifecycle — and only its URI rides in the overrides.

2. **The task definition is addressed by FAMILY, not ARN.** The deploy worker
   registers one task-definition family per (pipeline, node alias) with
   ``build_ecs_task_family_name(prefix, env, "pipe", pipeline_id[:8], alias)``;
   ``RunTask`` with a bare family resolves the latest ACTIVE revision. That
   makes image updates invisible to the ASL (no state-machine redeploy when
   only the container changed) and needs no dispatcher-to-deploy-worker
   channel beyond the shared naming helper. The alias arrives as
   ``context.step_name`` — the ASL generator names every node state after
   its alias and stamps ``$$.State.Name`` into the context.

3. **Dispatch is guarded against double-RunTask.** Step Functions retries
   this invoke on transient failure; if the first attempt actually started a
   task but the response was lost, a blind second ``RunTask`` would run the
   node twice concurrently. Each attempt therefore lists tasks tagged with
   this run's deterministic ``startedBy`` marker and no-ops when one is
   already PENDING/RUNNING.

Environment:
    ECS_CLUSTER_ARN            Cluster to run node tasks on.
    ECS_SUBNET_IDS             Comma-separated private subnet ids.
    ECS_SECURITY_GROUP_ID      Security group for node tasks.
    ECS_CONTAINER_NAME         Container name in the task definition
                               (default ``node`` — must match the deploy
                               worker's RegisterTaskDefinition).
    RESOURCE_PREFIX / ENVIRONMENT  Naming inputs for the family derivation.
    BATCH_JOB_QUEUE_ARN        AWS Batch job queue for aws_batch nodes (GPU
                               tier). Empty when the tier is not deployed;
                               an aws_batch dispatch then fails as a
                               contract error naming the missing wiring.
"""

from __future__ import annotations

import hashlib
import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware
from shared_utilities.resource_naming import build_ecs_task_family_name

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# ---------------------------------------------------------------------------
# Environment variables
# ---------------------------------------------------------------------------

ECS_CLUSTER_ARN = os.environ.get("ECS_CLUSTER_ARN", "")
ECS_SUBNET_IDS = os.environ.get("ECS_SUBNET_IDS", "")
ECS_SECURITY_GROUP_ID = os.environ.get("ECS_SECURITY_GROUP_ID", "")
ECS_CONTAINER_NAME = os.environ.get("ECS_CONTAINER_NAME", "node")
RESOURCE_PREFIX = os.environ.get("RESOURCE_PREFIX", "")
ENVIRONMENT = os.environ.get("ENVIRONMENT", "")
BATCH_JOB_QUEUE_ARN = os.environ.get("BATCH_JOB_QUEUE_ARN", "")

#: ``context.compute`` value that routes a dispatch to AWS Batch.
COMPUTE_AWS_BATCH = "aws_batch"
#: Batch job statuses that mean "a job for this run is already live".
_BATCH_LIVE_STATUSES = ("SUBMITTED", "PENDING", "RUNNABLE", "STARTING", "RUNNING")

#: Margin subtracted from the node's configured state timeout before it is
#: handed to the container as a soft deadline, so the in-container SIGALRM
#: guard raises a classified ``NodeTimeoutError`` (and SendTaskFailure fires)
#: BEFORE Step Functions declares a bare ``States.Timeout`` with no evidence.
_TIMEOUT_MARGIN_SECONDS = 60
_MIN_CONTAINER_TIMEOUT_SECONDS = 60


class NodeContractError(Exception):
    """Malformed dispatch event. Named to match the platform error taxonomy:

    Step Functions matches raised exceptions by CLASS NAME, and
    ``NodeContractError`` is in the non-retryable set — a payload that is
    structurally wrong will be structurally wrong on every retry.
    """


class NodeTransientError(Exception):
    """Retryable dispatch failure (capacity, throttling). Named for SFN."""


def _clients(overrides: dict[str, Any] | None = None) -> tuple[Any, Any]:
    """Return ``(ecs, s3)`` clients, honouring test overrides."""
    overrides = overrides or {}
    ecs = overrides.get("ecs") or boto3.client("ecs")
    s3 = overrides.get("s3") or boto3.client("s3")
    return ecs, s3


def _batch_client(overrides: dict[str, Any] | None = None) -> Any:
    overrides = overrides or {}
    return overrides.get("batch") or boto3.client("batch")


def _require(context_block: dict[str, Any], field: str) -> str:
    value = str(context_block.get(field) or "")
    if not value:
        raise NodeContractError(f"Dispatch context is missing required field {field!r}")
    return value


def started_by_marker(execution_id: str, instance_id: str) -> str:
    """Deterministic ``startedBy`` tag for one (execution, node instance) run.

    ``startedBy`` is capped at 36 characters, which neither the execution
    name nor the pair fits, so the pair is hashed. Deterministic on purpose:
    an SFN retry of the dispatcher must compute the same marker to find a
    task the lost first attempt already started. A state-level retry after a
    genuine node failure targets a task that has already STOPPED, so the
    PENDING/RUNNING filter does not suppress legitimate re-runs.
    """
    digest = hashlib.sha256(f"{execution_id}#{instance_id}".encode()).hexdigest()
    return f"node-{digest[:31]}"


def _task_already_running(ecs: Any, cluster: str, marker: str) -> str | None:
    """Return the ARN of a live task carrying ``marker``, if any."""
    for status in ("RUNNING", "PENDING"):
        response = ecs.list_tasks(cluster=cluster, startedBy=marker, desiredStatus=status)
        arns = response.get("taskArns") or []
        if arns:
            return str(arns[0])
    return None


def _batch_job_already_live(batch: Any, queue: str, marker: str) -> str | None:
    """Return the id of a live Batch job named ``marker``, if any.

    The job NAME is the deterministic run marker (Batch has no startedBy), so
    an SFN retry of the dispatcher finds the job a lost first attempt
    submitted. ListJobs filters by JOB_NAME across every status when
    ``filters`` is used, so live statuses are checked client-side.
    """
    response = batch.list_jobs(
        jobQueue=queue, filters=[{"name": "JOB_NAME", "values": [marker]}], maxResults=100
    )
    for job in response.get("jobSummaryList") or []:
        if job.get("status") in _BATCH_LIVE_STATUSES:
            return str(job.get("jobId") or "")
    return None


def _container_timeout_env(config: dict[str, Any]) -> list[dict[str, str]]:
    """Optional soft-deadline env for the container, from the node config.

    ``timeout_seconds`` in the node configuration is the STATE timeout the
    ASL generator emits; the container gets that minus a margin so its
    failure report beats the state's.
    """
    raw = config.get("timeout_seconds")
    try:
        timeout = int(raw)
    except (TypeError, ValueError):
        return []
    if timeout <= 0:
        return []
    soft = max(_MIN_CONTAINER_TIMEOUT_SECONDS, timeout - _TIMEOUT_MARGIN_SECONDS)
    return [{"name": "NODE_TIMEOUT_SECONDS", "value": str(soft)}]


@background_middleware(logger, tracer, metrics)
def handler(
    event: dict[str, Any],
    context: LambdaContext,  # noqa: ARG001 — required by the Lambda signature
    *,
    clients: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Start the Fargate task for one ecs_fargate node execution.

    Returns a small descriptor for observability; under
    ``.waitForTaskToken`` the state ignores the return value and waits for
    the container's callback.
    """
    task_token = str(event.get("taskToken") or "")
    if not task_token:
        raise NodeContractError(
            "Dispatcher invoked without a taskToken; ecs_fargate states must "
            "use the .waitForTaskToken integration."
        )
    context_block = event.get("context")
    if not isinstance(context_block, dict):
        raise NodeContractError("Dispatcher event carries no context block")

    pipeline_id = _require(context_block, "pipeline_id")
    execution_id = _require(context_block, "execution_id")
    instance_id = _require(context_block, "instance_id")
    data_bucket = _require(context_block, "data_bucket")
    execution_prefix = _require(context_block, "execution_prefix")
    # The node's alias — the ASL generator names each state after the alias
    # and stamps $$.State.Name into the context as step_name.
    alias = _require(context_block, "step_name")

    is_batch = str(context_block.get("compute") or "") == COMPUTE_AWS_BATCH
    if is_batch and not BATCH_JOB_QUEUE_ARN:
        raise NodeContractError(
            "This node runs on the AWS Batch GPU tier (compute=aws_batch) but the "
            "dispatcher has no BATCH_JOB_QUEUE_ARN; enable the Batch GPU node compute "
            "in the pipelines service stack."
        )
    if not is_batch and (not ECS_CLUSTER_ARN or not ECS_SUBNET_IDS or not ECS_SECURITY_GROUP_ID):
        raise NodeTransientError(
            "Dispatcher is missing ECS wiring (ECS_CLUSTER_ARN / ECS_SUBNET_IDS "
            "/ ECS_SECURITY_GROUP_ID); check the pipelines service deployment."
        )

    ecs, s3 = _clients(clients)
    marker = started_by_marker(execution_id, instance_id)

    if is_batch:
        live_job = _batch_job_already_live(_batch_client(clients), BATCH_JOB_QUEUE_ARN, marker)
        if live_job:
            logger.info(
                "Batch job already live for this node run; not submitting another",
                extra={"job_id": live_job, "job_name": marker, "instance_id": instance_id},
            )
            return {"dispatched": False, "job_id": live_job, "job_name": marker}
    else:
        existing = _task_already_running(ecs, ECS_CLUSTER_ARN, marker)
        if existing:
            logger.info(
                "Task already live for this node run; not starting another",
                extra={"task_arn": existing, "started_by": marker, "instance_id": instance_id},
            )
            return {"dispatched": False, "task_arn": existing, "started_by": marker}

    # dispatch.json goes under the node's step folder — the adapter reads it,
    # and it stays inspectable as step evidence after the run.
    #
    # The taskToken is deliberately STRIPPED from what is persisted. A task
    # token is a capability, not an identifier: anyone holding it can call
    # SendTaskSuccess/SendTaskFailure and forge this step's outcome. The API
    # role can read s3:GetObject on this bucket's executions/* prefix and the
    # step-documents route serves from it, so persisting the token would put a
    # live forgery credential behind an ordinary read path — and this object is
    # kept on purpose after the run, so it would outlive the state it unlocks.
    # It travels in the container override instead (see NODE_TASK_TOKEN below),
    # which is not persisted anywhere and stays far inside RunTask's 8 KiB
    # override budget; only the bulky context block needs the S3 indirection.
    dispatch_key = f"{execution_prefix}nodes/{instance_id}/dispatch.json"
    dispatch_uri = f"s3://{data_bucket}/{dispatch_key}"
    persisted_event = {k: v for k, v in event.items() if k != "taskToken"}
    s3.put_object(
        Bucket=data_bucket,
        Key=dispatch_key,
        Body=json.dumps(persisted_event).encode("utf-8"),
        ContentType="application/json",
    )

    family = build_ecs_task_family_name(
        RESOURCE_PREFIX, ENVIRONMENT, "pipe", pipeline_id[:8], alias
    )
    environment = [
        {"name": "NODE_DISPATCH_URI", "value": dispatch_uri},
        {"name": "NODE_TASK_TOKEN", "value": task_token},
        *_container_timeout_env(
            context_block.get("config") if isinstance(context_block.get("config"), dict) else {}
        ),
    ]

    if str(context_block.get("compute") or "") == COMPUTE_AWS_BATCH:
        return _dispatch_batch(
            batch=_batch_client(clients),
            job_definition=family,
            marker=marker,
            environment=environment,
            dispatch_uri=dispatch_uri,
            pipeline_id=pipeline_id,
            execution_id=execution_id,
            instance_id=instance_id,
        )

    try:
        response = ecs.run_task(
            cluster=ECS_CLUSTER_ARN,
            taskDefinition=family,
            launchType="FARGATE",
            startedBy=marker,
            networkConfiguration={
                "awsvpcConfiguration": {
                    "subnets": [s for s in ECS_SUBNET_IDS.split(",") if s],
                    "securityGroups": [ECS_SECURITY_GROUP_ID],
                    "assignPublicIp": "DISABLED",
                }
            },
            overrides={
                "containerOverrides": [{"name": ECS_CONTAINER_NAME, "environment": environment}]
            },
            propagateTags="TASK_DEFINITION",
        )
    except Exception as exc:
        # ClientException("TaskDefinition not found") means the deploy worker
        # never registered the family — permanently wrong until a redeploy.
        # Everything else (capacity, throttling) is worth the state's Retry.
        message = str(exc)
        if "TaskDefinition" in message and "not" in message.lower():
            raise NodeContractError(
                f"No ACTIVE task definition for family {family!r}; the pipeline "
                "deploy did not provision this ecs_fargate node."
            ) from exc
        raise NodeTransientError(f"RunTask failed for family {family!r}: {message}") from exc

    failures = response.get("failures") or []
    if failures:
        # RunTask reports capacity problems as failures with a 200, not as
        # exceptions. Retryable by definition — capacity comes back.
        reasons = "; ".join(f"{f.get('reason', '?')}({f.get('detail', '')})" for f in failures)
        raise NodeTransientError(f"RunTask returned no task for family {family!r}: {reasons}")

    task_arn = str((response.get("tasks") or [{}])[0].get("taskArn") or "")
    metrics.add_metric(name="EcsNodeTasksStarted", unit=MetricUnit.Count, value=1)
    logger.info(
        "Fargate node task started",
        extra={
            "task_arn": task_arn,
            "family": family,
            "started_by": marker,
            "dispatch_uri": dispatch_uri,
            "pipeline_id": pipeline_id,
            "execution_id": execution_id,
            "instance_id": instance_id,
        },
    )
    return {
        "dispatched": True,
        "task_arn": task_arn,
        "family": family,
        "started_by": marker,
        "dispatch_uri": dispatch_uri,
    }


def _dispatch_batch(
    *,
    batch: Any,
    job_definition: str,
    marker: str,
    environment: list[dict[str, str]],
    dispatch_uri: str,
    pipeline_id: str,
    execution_id: str,
    instance_id: str,
) -> dict[str, Any]:
    """Submit the node's AWS Batch job (GPU tier) and return.

    The job definition is addressed by NAME — the same ``build_ecs_task_family_name``
    the Fargate path uses as a task-definition family — and SubmitJob resolves
    the latest ACTIVE revision, so image updates never touch the ASL. The job
    name is the deterministic run marker (the double-dispatch guard's key).
    The token and dispatch URI ride as container environment overrides exactly
    as they do in RunTask's containerOverrides.
    """
    try:
        response = batch.submit_job(
            jobName=marker,
            jobQueue=BATCH_JOB_QUEUE_ARN,
            jobDefinition=job_definition,
            containerOverrides={"environment": environment},
            propagateTags=True,
            tags={
                "PipelineId": pipeline_id,
                "ExecutionId": execution_id,
                "NodeInstanceId": instance_id,
            },
        )
    except Exception as exc:
        message = str(exc)
        # ClientException("JobDefinition ... not found / INACTIVE") means the
        # deploy worker never registered it — wrong until a redeploy.
        if "job definition" in message.lower() or "jobdefinition" in message.lower():
            raise NodeContractError(
                f"No ACTIVE Batch job definition named {job_definition!r}; the pipeline "
                "deploy did not provision this aws_batch node."
            ) from exc
        raise NodeTransientError(f"SubmitJob failed for {job_definition!r}: {message}") from exc

    job_id = str(response.get("jobId") or "")
    metrics.add_metric(name="BatchNodeJobsSubmitted", unit=MetricUnit.Count, value=1)
    logger.info(
        "Batch node job submitted",
        extra={
            "job_id": job_id,
            "job_definition": job_definition,
            "job_name": marker,
            "job_queue": BATCH_JOB_QUEUE_ARN,
            "dispatch_uri": dispatch_uri,
            "pipeline_id": pipeline_id,
            "execution_id": execution_id,
            "instance_id": instance_id,
        },
    )
    return {
        "dispatched": True,
        "job_id": job_id,
        "job_definition": job_definition,
        "job_name": marker,
        "dispatch_uri": dispatch_uri,
    }
