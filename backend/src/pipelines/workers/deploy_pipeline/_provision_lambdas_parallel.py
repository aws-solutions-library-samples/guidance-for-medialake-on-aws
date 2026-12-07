"""Parallel Lambda provisioning coordinator for Tier 2 of the Deploy Lambda.

This is the fan-out coordinator that translates a :class:`~domain.incremental.ResourceDiff` into concurrent
``CreateFunction`` / ``UpdateFunctionCode`` / ``UpdateFunctionConfiguration``
calls against the AWS Lambda control plane. It is invoked after Tier 1
(IAM execution role) has completed and before Tier 3 (Step Functions state
machine), and it is the only place in the Deploy Lambda that touches more
than a single Lambda function at a time.

The coordinator sticks to four invariants:

* **Pre-flight before fan-out.** Every ``s3://`` artifact URI referenced by
  ``diff.lambdas_to_create`` or ``diff.lambdas_to_update_code`` is
  validated with an S3 ``HeadObject`` before a single worker is dispatched.
  A missing key raises :class:`DeployError` with code
  ``PIPE_PROVISION_ARTIFACT_MISSING`` so the outer handler can roll back
  the (Tier 1) IAM role and fail the deploy cleanly.
  and keeps the Lambda-control-plane quota untouched when the build
  pipeline hasn't published a fresh ZIP yet.
* **Bounded parallelism.** All submissions fan out through a single
  :class:`concurrent.futures.ThreadPoolExecutor` with ``max_workers=10``
  (default) — the documented concurrent-``CreateFunction`` ceiling the
  AWS Lambda service enforces per account.
* **Retry on soft-throttles.** Every Lambda call is wrapped in
  :func:`_create_lambda_with_retry`, which treats
  ``TooManyRequestsException`` as retryable up to ``max_retries=3`` times
  with an exponential backoff of ``1.5 ** attempt`` seconds. This

* **Atomic tracking.** Every successful ``CreateFunction`` call registers
  the new ARN with the caller-supplied :class:`ResourceTracker`. If *any*
  future raises, the coordinator stops submitting new work, waits for
  in-flight futures to settle so their ARNs can still be tracked, then
  re-raises wrapped in :class:`DeployError`. The outer handler then calls
  :meth:`ResourceTracker.rollback_all` and every Lambda created in this
  tier — successful or in-flight — is deleted.

Updates (``update_lambda_code`` / ``update_lambda_configuration``) are
**not** tracked because they target Lambdas that already exist and were
tracked at an earlier deploy; rolling them back is not the Deploy
Lambda's job. Deletes (``diff.lambdas_to_delete``) are best-effort after
the parallel phase — they tidy up Lambdas that the new graph no longer
references, so a failure is logged as a warning but does not abort the
deploy.

Covers:
    * Resources provisioned in strictly ordered tiers; this module
      covers Tier 2 only.
    * ``ThreadPoolExecutor(max_workers=10)``.
    * Retry on ``TooManyRequestsException`` with
      ``1.5 ** attempt`` backoff.
    * S3 ``HeadObject`` pre-flight on every artifact URI.
    * Failure aborts further submissions and propagates to
      rollback via re-raise.
    * Unchanged Lambdas copy ARNs with zero AWS calls.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from concurrent.futures import FIRST_EXCEPTION, Future, ThreadPoolExecutor, wait
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain.incremental import ResourceDiff
from domain.models import NodeConfig
from infra.resource_tracker import ResourceTracker, safe_delete

try:  # Lambda layout (flat) first, package layout for tests second.
    from step_sizing import step_definition
except ImportError:  # pragma: no cover — exercised only under the test import path
    from .step_sizing import step_definition


def _batch_timeout(node: NodeConfig) -> int | None:
    """A Batch attempt's limit: the step's own time limit, else its legacy parameter."""
    step = node.compute.timeout_seconds if node.compute else None
    return int(step or (node.configuration or {}).get("timeout_seconds") or 0) or None


if TYPE_CHECKING:
    from infra.provisioner import PipelineProvisioner

__all__ = ["DeployError", "provision_lambdas_parallel"]

logger = Logger(child=True)


# ---------------------------------------------------------------------------
# DeployError
# ---------------------------------------------------------------------------


class DeployError(Exception):
    """Deploy Lambda failure with a stable error code, stage, and message.

    Raised by the Tier 2 coordinator (and reused across the Deploy Lambda
    dispatch paths in a follow-up task) so that the outer handler can
    populate ``pipeline.deployment_error`` with a machine-readable payload.

    Attributes:
        code: Stable error code (e.g. ``"PIPE_PROVISION_ARTIFACT_MISSING"``)
            that the frontend and observability layer can key on.
        stage: Provisioning stage the failure occurred in (e.g.
            ``"tier2_preflight"`` or ``"tier2"``).
        message: Human-readable description, including the offending
            resource URI / name whenever that context is available.
    """

    __slots__ = ("code", "stage", "message")

    def __init__(self, code: str, stage: str, message: str) -> None:
        self.code = code
        self.stage = stage
        self.message = message
        super().__init__(f"[{code}] {stage}: {message}")


# ---------------------------------------------------------------------------
# Retry helper
# ---------------------------------------------------------------------------


def _default_backoff(attempt: int) -> float:
    """Default exponential backoff — ``1.5 ** attempt`` seconds.

    Attempts are zero-indexed, so
    the backoff sequence for three attempts is ``[1.0, 1.5, 2.25]``.
    """
    return 1.5**attempt


def _create_lambda_with_retry(
    fn: Callable[[], Any],
    *,
    attempts: int = 5,
    backoff: Callable[[int], float] = _default_backoff,
    jitter_ratio: float = 0.0,
) -> Any:
    """Invoke ``fn`` up to ``attempts`` times, retrying on Lambda throttles.

    Only ``TooManyRequestsException`` is retried — every other
    :class:`~botocore.exceptions.ClientError` (and every non-``ClientError``
    exception) is re-raised immediately because it indicates a permanent
    failure rather than a soft control-plane throttle.

    Between attempts the function sleeps ``backoff(attempt)`` seconds,
    where ``attempt`` is zero-indexed. The last attempt does *not* sleep
    before raising, so the caller never waits after the terminal failure.

    Args:
        fn: Zero-argument callable that performs the Lambda API call.
            Typically a ``lambda`` that captures the node, role ARN, and
            provisioner, e.g. ``lambda: provisioner.create_node_lambda(...)``.
        attempts: Maximum number of invocations. Defaults to 3.
        backoff: Strategy mapping zero-indexed attempt number to sleep
            seconds. Defaults to :func:`_default_backoff`
            (``1.5 ** attempt``).
        jitter_ratio: When > 0, each sleep is multiplied by
            ``1 + random.uniform(0, jitter_ratio)`` so that many workers
            throttled in the same instant do not retry in lockstep (a
            thundering herd that would immediately re-throttle). The base
            backoff remains the floor; jitter only *adds* delay. Defaults to
            ``0.0`` (deterministic schedule) for callers that assert exact
            sleeps; the parallel coordinator passes a non-zero ratio.

    Returns:
        Whatever the last successful invocation of ``fn`` returned —
        typically a Lambda function ARN.

    Raises:
        Exception: Re-raises the final exception after all retries are
            exhausted or any non-throttle error is encountered.
    """
    if attempts < 1:
        raise ValueError("attempts must be >= 1")

    last_exc: BaseException | None = None
    for attempt in range(attempts):
        try:
            return fn()
        except ClientError as exc:
            error_code = (exc.response or {}).get("Error", {}).get("Code", "")
            if error_code not in (
                "TooManyRequestsException",
                "InvalidParameterValueException",
                "ResourceConflictException",
            ):
                raise
            last_exc = exc
            if attempt >= attempts - 1:
                break
            sleep_seconds = backoff(attempt)
            # IAM role propagation usually takes 5-10s but can exceed 20s when
            # many pipelines deploy at once (observed live: 2 of 9 hydration
            # deploys lost the race with the previous flat 5s floor and their
            # rollback deleted the role, wedging them until a manual redeploy).
            # Escalate the floor per attempt — 10s, 20s, 30s… — so the default
            # 3 attempts give a ~30s propagation budget instead of ~10s. The
            # floor only applies to this error class; throttles keep the fast
            # exponential schedule.
            if error_code == "InvalidParameterValueException":
                sleep_seconds = max(sleep_seconds, 10.0 * (attempt + 1))
            # Decorrelate concurrent workers so a shared throttle instant does
            # not produce a synchronized retry that immediately re-throttles.
            if jitter_ratio > 0.0:
                sleep_seconds *= 1.0 + random.uniform(0.0, jitter_ratio)
            logger.warning(
                "Lambda control-plane throttled or role not propagated; retrying",
                extra={
                    "attempt": attempt + 1,
                    "max_attempts": attempts,
                    "sleep_seconds": sleep_seconds,
                    "error_code": error_code,
                },
            )
            time.sleep(sleep_seconds)
    # All attempts exhausted with TooManyRequestsException.
    assert last_exc is not None  # noqa: S101 — loop invariant
    raise last_exc


# ---------------------------------------------------------------------------
# S3 pre-flight
# ---------------------------------------------------------------------------


def _parse_s3_uri(s3_uri: str) -> tuple[str, str]:
    """Parse ``s3://bucket/key`` into ``(bucket, key)``.

    Raises :class:`ValueError` if the scheme is not ``s3`` or the URI is
    otherwise malformed; callers upstream of :func:`_head_object_preflight`
    translate this into a :class:`DeployError`.
    """
    parsed = urlparse(s3_uri)
    if parsed.scheme != "s3" or not parsed.netloc:
        raise ValueError(f"invalid s3 URI: {s3_uri!r}")
    return parsed.netloc, parsed.path.lstrip("/")


_S3_MISSING_ERROR_CODES = frozenset({"404", "NoSuchKey", "NotFound", "NoSuchBucket"})


def _head_object_preflight(s3_client: Any, s3_uri: str) -> None:
    """Issue an S3 ``HeadObject`` for ``s3_uri`` and surface errors as ``DeployError``.

    Used to fail fast before dispatching any worker when the build
    pipeline hasn't published a ZIP yet — rolling back an IAM role is
    far cheaper than rolling back half-created Lambda functions.

    Args:
        s3_client: A boto3 S3 client (or test double).
        s3_uri: ``s3://bucket/key`` URI to validate.

    Raises:
        DeployError: With code ``PIPE_PROVISION_ARTIFACT_MISSING`` if the
            object does not exist; with code ``PIPE_PROVISION_GENERIC``
            for any other ``ClientError`` (e.g. ``AccessDenied``) or URI
            parse error.
    """
    try:
        bucket, key = _parse_s3_uri(s3_uri)
    except ValueError as exc:
        raise DeployError(
            "PIPE_PROVISION_GENERIC",
            "tier2_preflight",
            f"Invalid artifact URI: {s3_uri} ({exc})",
        ) from exc

    try:
        s3_client.head_object(Bucket=bucket, Key=key)
    except ClientError as exc:
        error_code = (exc.response or {}).get("Error", {}).get("Code", "")
        status_code = (exc.response or {}).get("ResponseMetadata", {}).get("HTTPStatusCode")
        if error_code in _S3_MISSING_ERROR_CODES or status_code == 404:
            raise DeployError(
                "PIPE_PROVISION_ARTIFACT_MISSING",
                "tier2_preflight",
                f"Missing artifact: {s3_uri}",
            ) from exc
        raise DeployError(
            "PIPE_PROVISION_GENERIC",
            "tier2_preflight",
            f"S3 HeadObject failed for {s3_uri}: {exc}",
        ) from exc


# ---------------------------------------------------------------------------
# Coordinator
# ---------------------------------------------------------------------------


def _build_node_index(nodes: list[NodeConfig]) -> dict[str, NodeConfig]:
    """Return ``{instance_id: node}`` for the given nodes.

    The Deploy Lambda hits this map O(N) times while collecting diff
    operations; a single dict build is cheaper than repeated linear
    scans and keeps the coordinator's inner loops readable.
    """
    return {node.instance_id: node for node in nodes}


def _collect_preflight_uris(
    diff: ResourceDiff,
    node_index: dict[str, NodeConfig],
    artifact_resolver: Callable[[str], tuple[str, str]],
) -> list[str]:
    """Return the ordered, de-duplicated list of S3 URIs to HeadObject.

    Order is preserved so the first missing artifact surfaces a
    deterministic error message. Duplicates are collapsed — several
    instances of the same node type share an S3 URI and there is no
    point paying for the same HeadObject twice.
    """
    seen: set[str] = set()
    uris: list[str] = []

    for node in diff.lambdas_to_create:
        s3_uri, _ = artifact_resolver(node.node_type)
        if s3_uri and s3_uri not in seen:
            seen.add(s3_uri)
            uris.append(s3_uri)

    for instance_id, s3_uri in diff.lambdas_to_update_code.items():
        # Defensive: skip nodes that vanished from the graph between diff
        # computation and this call (shouldn't happen but keeps the
        # coordinator total).
        if instance_id not in node_index:
            continue
        if s3_uri and s3_uri not in seen:
            seen.add(s3_uri)
            uris.append(s3_uri)

    return uris


def _make_delete_fn(provisioner: PipelineProvisioner) -> Callable[[str], None]:
    """Build a tracker delete callback for a newly-created Lambda.

    Wraps :meth:`PipelineProvisioner._delete_lambda` in
    :func:`~infra.resource_tracker.safe_delete` so that
    ``ResourceNotFoundException`` is treated as success — a retry after
    partial rollback must not raise when the Lambda is already gone.
    """

    def _delete(arn: str) -> None:
        safe_delete(lambda: provisioner._delete_lambda(arn))  # noqa: SLF001

    return _delete


def provision_lambdas_parallel(
    *,
    diff: ResourceDiff,
    nodes: list[NodeConfig],
    role_arn: str,
    provisioner: PipelineProvisioner,
    artifact_resolver: Callable[[str], tuple[str, str]],
    tracker: ResourceTracker,
    pipeline_id: str,
    max_workers: int = 10,
    max_retries: int = 3,
    retry_jitter_ratio: float = 0.5,
    node_definitions: dict[str, Any] | None = None,
    service_env: dict[str, str] | None = None,
    node_env: dict[str, dict[str, str]] | None = None,
    layer_arns_resolver: Callable[..., list[str]] | None = None,
) -> dict[str, str]:
    """Fan out the Tier 2 Lambda operations for a single deploy.

    Returns ``{node_alias: lambda_arn}`` covering every desired non-trigger
    node — the union of ``diff.lambdas_unchanged`` (copied verbatim from
    the existing manifest) and the newly created / updated Lambdas.

    The caller is expected to have already provisioned the Tier 1 IAM
    execution role and registered it with ``tracker``; on any exception
    raised by this function the outer handler calls
    :meth:`ResourceTracker.rollback_all` to tear down both the role and
    every Lambda this function managed to create before failing.

    Args:
        diff: :class:`ResourceDiff` produced by
            :func:`domain.incremental.compute_resource_diff`.
        nodes: Desired non-trigger nodes (same list the diff was computed
            from). Used to resolve ``instance_id`` → :class:`NodeConfig`
            for ``update_code`` and ``update_config`` operations.
        role_arn: Execution role ARN for newly created Lambdas.
        provisioner: :class:`PipelineProvisioner` used for all AWS calls.
        artifact_resolver: Callable returning ``(s3_uri, code_sha256)``
            for a node type. Only the ``s3_uri`` is consumed here; the
            hash is used by the diff engine upstream.
        tracker: :class:`ResourceTracker` to register newly-created
            Lambdas with so that rollback can delete them on failure.
        pipeline_id: Owning pipeline ID — forwarded to the provisioner so
            AWS resource names follow the ``{prefix}-{env}-pipe-...``
            convention.
        max_workers: Size of the thread pool. Defaults to 10 (AWS Lambda
            concurrent ``CreateFunction`` ceiling). The deploy handler makes
            this tunable via the ``DEPLOY_MAX_WORKERS`` env var.
        max_retries: Maximum attempts per Lambda call. Defaults to 3
            (tunable via ``DEPLOY_MAX_RETRIES``).
        retry_jitter_ratio: Multiplicative jitter applied to each retry
            backoff (``0.5`` → up to +50%). Decorrelates concurrent workers'
            retries after a shared throttle instant so they don't retry in
            lockstep and immediately re-throttle. Defaults to 0.5.
        node_definitions: Optional map of node_type → node-definition dict
            containing at minimum a ``"runtime"`` key (e.g.
            ``"python3.13"`` or ``"nodejs24.x"``). When provided, each
            ``create_node_lambda`` call receives the correct runtime.
        service_env: Optional dict of service-level env vars (e.g.
            ``PLATFORM_API_BASE_URL``, ``CONTENT_BUCKET``) injected into
            every node Lambda as ``extra_env``. Identity keys always win.
        node_env: Optional ``{instance_id: {var: value}}`` merged over
            ``service_env`` for that node only — its integration bindings
            (``ML_NODE_INTEGRATIONS``). Must match what the diff's env builder
            produced, or the next deploy sees a phantom config change.
        layer_arns_resolver: Optional callable
            ``(runtime, *, node_layers, node_type) -> [layer_arns]`` resolving the
            middleware layers for a runtime PLUS the node's manifest-declared
            layers. It RAISES on an unresolvable layer name or on
            exceeding Lambda's five-layer ceiling — deliberately, because a
            silently dropped layer is an ImportError at first invocation in a node
            that deployed cleanly. When omitted, no layers are attached.

    Returns:
        ``{node_alias: lambda_arn}`` for every desired non-trigger node.

    Raises:
        DeployError: With code ``PIPE_PROVISION_ARTIFACT_MISSING`` when
            pre-flight finds a missing artifact, or
            ``PIPE_PROVISION_GENERIC`` when any worker raises.
    """
    node_index = _build_node_index(nodes)

    def _env_for(node: NodeConfig) -> dict[str, str] | None:
        extra = (node_env or {}).get(node.instance_id)
        if not extra:
            return service_env
        return {**(service_env or {}), **extra}

    # ------------------------------------------------------------------
    # Seed from unchanged Lambdas (zero API calls)
    # ------------------------------------------------------------------
    lambda_arns: dict[str, str] = {}
    for instance_id, arn in diff.lambdas_unchanged.items():
        node = node_index.get(instance_id)
        if node is None:
            # Manifest contains a Lambda for a node the caller didn't
            # include in ``nodes``. Treat as a programming error rather
            # than silently dropping the ARN — the SFN generator needs
            # every desired node to have an alias-keyed entry.
            raise DeployError(
                "PIPE_PROVISION_GENERIC",
                "tier2",
                f"Unchanged Lambda {instance_id} not present in desired nodes",
            )
        lambda_arns[node.alias] = arn

    # ------------------------------------------------------------------
    # Pre-flight every artifact URI (fails fast before fan-out)
    # ------------------------------------------------------------------
    preflight_uris = _collect_preflight_uris(diff, node_index, artifact_resolver)
    for s3_uri in preflight_uris:
        _head_object_preflight(provisioner._s3, s3_uri)  # noqa: SLF001

    # Nothing to do? Return the unchanged map as-is.
    has_work = bool(
        diff.lambdas_to_create
        or diff.lambdas_to_update_code
        or diff.lambdas_to_update_config
        or diff.lambdas_to_delete
    )
    if not has_work:
        logger.info(
            "Tier 2: no Lambda work to do; returning unchanged map",
            extra={"pipeline_id": pipeline_id, "unchanged": len(lambda_arns)},
        )
        return lambda_arns

    # ------------------------------------------------------------------
    # Fan out create / update_code / update_config
    # ------------------------------------------------------------------
    delete_fn = _make_delete_fn(provisioner)
    # Each entry: Future → (op_type, node). ``op_type`` is used both
    # for logging and to decide whether to track the resulting ARN.
    futures: dict[Future[str], tuple[str, NodeConfig]] = {}

    with ThreadPoolExecutor(
        max_workers=max_workers,
        thread_name_prefix=f"deploy-{pipeline_id[:8]}-tier2",
    ) as executor:
        for node in diff.lambdas_to_create:
            s3_uri, _ = artifact_resolver(node.node_type)
            node_defn = step_definition((node_definitions or {}).get(node.node_type, {}), node)
            runtime = str(node_defn.get("runtime", "python3.13"))
            packaging = str(node_defn.get("packaging", "zip"))
            execution_pattern = str(node_defn.get("execution_pattern", "lambda"))
            image_uri = node_defn.get("image_uri") or None
            memory_mb = int(node_defn.get("memory_mb") or 0) or None
            timeout_s = int(node_defn.get("timeout_s") or 0) or None
            ephemeral_mb = int(node_defn.get("ephemeral_storage_mb") or 0) or None
            architecture = node_defn.get("architecture") or None
            node_handler = node_defn.get("handler") or None

            # aws_batch nodes (GPU tier): a Batch job definition, registered
            # through the same fan-out/tracker machinery as everything else.
            if execution_pattern == "aws_batch":
                batch_timeout = _batch_timeout(node)

                def _submit_create_jobdef(
                    node: NodeConfig = node,
                    image_uri: str | None = image_uri,
                    memory_mb: int | None = memory_mb,
                    architecture: str | None = architecture,
                    batch_timeout: int | None = batch_timeout,
                    vcpus: int | None = int(node_defn.get("vcpus") or 0) or None,
                    gpu_count: int = int(node_defn.get("gpu_count") or 1),
                ) -> str:
                    return _create_lambda_with_retry(
                        lambda: provisioner.create_node_job_definition(
                            pipeline_id,
                            node,
                            image_uri or "",
                            task_role_arn=role_arn,
                            memory_mb=memory_mb,
                            extra_env=service_env,
                            architecture=architecture,
                            timeout_seconds=batch_timeout,
                            vcpus=vcpus,
                            gpu_count=gpu_count,
                        ),
                        attempts=max_retries,
                        jitter_ratio=retry_jitter_ratio,
                    )

                futures[executor.submit(_submit_create_jobdef)] = ("create", node)
                continue

            # ecs_fargate nodes have no Lambda at all: their compute is an ECS
            # task definition and their state invokes the shared dispatcher.
            # Registered through the same fan-out/tracker machinery so rollback
            # and retry semantics are identical to Lambda nodes.
            if execution_pattern == "ecs_fargate":
                ephemeral_gb = int(node_defn.get("ephemeral_storage_gb") or 0) or None

                def _submit_create_taskdef(
                    node: NodeConfig = node,
                    image_uri: str | None = image_uri,
                    memory_mb: int | None = memory_mb,
                    architecture: str | None = architecture,
                    ephemeral_gb: int | None = ephemeral_gb,
                    cpu_units: int | None = int(node_defn.get("cpu_units") or 0) or None,
                ) -> str:
                    return _create_lambda_with_retry(
                        lambda: provisioner.create_node_task_definition(
                            pipeline_id,
                            node,
                            image_uri or "",
                            # The container runs as the PER-PIPELINE role, the
                            # same identity this pipeline's node Lambdas use —
                            # required by the derived bucket's tenant-isolation
                            # policy, which denies any writer not named
                            # {prefix}-{env}-pipe-role-*.
                            task_role_arn=role_arn,
                            memory_mb=memory_mb,
                            extra_env=service_env,
                            # The image build publishes the platform it built
                            # for; the task definition must match it.
                            architecture=architecture,
                            ephemeral_storage_gb=ephemeral_gb,
                            cpu_units=cpu_units,
                        ),
                        attempts=max_retries,
                        jitter_ratio=retry_jitter_ratio,
                    )

                futures[executor.submit(_submit_create_taskdef)] = ("create", node)
                continue

            # Image functions cannot carry layers. Manifest-declared layer names
            # go through the resolver with the runtime so it resolves each
            # to an ARN and enforces the five-layer ceiling. A container node never
            # reaches it, which is also why a container manifest declaring `layers`
            # is rejected at SEED time rather than silently ignored here.
            layers = (
                []
                if packaging == "container"
                else (
                    layer_arns_resolver(
                        runtime,
                        node_layers=list(node_defn.get("layers") or []),
                        node_type=node.node_type,
                    )
                    if layer_arns_resolver
                    else []
                )
            )

            def _submit_create(
                node: NodeConfig = node,
                s3_uri: str = s3_uri,
                runtime: str = runtime,
                layers: list[str] = layers,
                packaging: str = packaging,
                image_uri: str | None = image_uri,
                memory_mb: int | None = memory_mb,
                timeout_s: int | None = timeout_s,
                ephemeral_mb: int | None = ephemeral_mb,
                architecture: str | None = architecture,
                node_handler: str | None = node_handler,
            ) -> str:
                # Only container nodes send the packaging/image_uri kwargs, so
                # the zip provisioning call stays byte-identical to before.
                pkg_kwargs = (
                    {"packaging": "container", "image_uri": image_uri}
                    if packaging == "container"
                    else {}
                )
                return _create_lambda_with_retry(
                    lambda: provisioner.create_node_lambda(
                        pipeline_id,
                        node,
                        role_arn,
                        s3_uri,
                        runtime=runtime,
                        handler=node_handler,
                        architecture=architecture,
                        layer_arns=layers if layers else None,
                        extra_env=_env_for(node),
                        memory_mb=memory_mb,
                        timeout_s=timeout_s,
                        ephemeral_storage_mb=ephemeral_mb,
                        # CREATE-routed: an existing function is an orphan from
                        # a failed/rolled-back deploy whose managed-key
                        # env-decrypt grant may be bound to a dead RoleId.
                        # Delete + recreate so the grant is
                        # re-minted; an in-place update would ship a function
                        # that fails every cold start with
                        # KMSAccessDeniedException.
                        recreate_on_conflict=True,
                        **pkg_kwargs,
                    ),
                    attempts=max_retries,
                    jitter_ratio=retry_jitter_ratio,
                )

            futures[executor.submit(_submit_create)] = ("create", node)

        for instance_id, s3_uri in diff.lambdas_to_update_code.items():
            node = node_index[instance_id]
            node_defn = step_definition((node_definitions or {}).get(node.node_type, {}), node)
            runtime = str(node_defn.get("runtime", "python3.13"))
            packaging = str(node_defn.get("packaging", "zip"))
            execution_pattern = str(node_defn.get("execution_pattern", "lambda"))
            image_uri = node_defn.get("image_uri") or None
            memory_mb = int(node_defn.get("memory_mb") or 0) or None
            timeout_s = int(node_defn.get("timeout_s") or 0) or None
            ephemeral_mb = int(node_defn.get("ephemeral_storage_mb") or 0) or None
            architecture = node_defn.get("architecture") or None
            node_handler = node_defn.get("handler") or None

            # An aws_batch "code update" is likewise a fresh job-definition revision.
            if execution_pattern == "aws_batch":
                batch_timeout = _batch_timeout(node)

                def _submit_update_jobdef(
                    node: NodeConfig = node,
                    image_uri: str | None = image_uri,
                    memory_mb: int | None = memory_mb,
                    architecture: str | None = architecture,
                    batch_timeout: int | None = batch_timeout,
                    vcpus: int | None = int(node_defn.get("vcpus") or 0) or None,
                    gpu_count: int = int(node_defn.get("gpu_count") or 1),
                ) -> str:
                    return _create_lambda_with_retry(
                        lambda: provisioner.create_node_job_definition(
                            pipeline_id,
                            node,
                            image_uri or "",
                            task_role_arn=role_arn,
                            memory_mb=memory_mb,
                            extra_env=service_env,
                            architecture=architecture,
                            timeout_seconds=batch_timeout,
                            vcpus=vcpus,
                            gpu_count=gpu_count,
                        ),
                        attempts=max_retries,
                        jitter_ratio=retry_jitter_ratio,
                    )

                futures[executor.submit(_submit_update_jobdef)] = ("update_code", node)
                continue

            # An ecs_fargate "code update" (new image digest) registers a fresh
            # task-definition revision — RegisterTaskDefinition is create-only,
            # so create and update are literally the same call.
            if execution_pattern == "ecs_fargate":
                ephemeral_gb = int(node_defn.get("ephemeral_storage_gb") or 0) or None

                def _submit_update_taskdef(
                    node: NodeConfig = node,
                    image_uri: str | None = image_uri,
                    memory_mb: int | None = memory_mb,
                    architecture: str | None = architecture,
                    ephemeral_gb: int | None = ephemeral_gb,
                    cpu_units: int | None = int(node_defn.get("cpu_units") or 0) or None,
                ) -> str:
                    return _create_lambda_with_retry(
                        lambda: provisioner.create_node_task_definition(
                            pipeline_id,
                            node,
                            image_uri or "",
                            # The container runs as the PER-PIPELINE role, the
                            # same identity this pipeline's node Lambdas use —
                            # required by the derived bucket's tenant-isolation
                            # policy, which denies any writer not named
                            # {prefix}-{env}-pipe-role-*.
                            task_role_arn=role_arn,
                            memory_mb=memory_mb,
                            extra_env=service_env,
                            architecture=architecture,
                            ephemeral_storage_gb=ephemeral_gb,
                            cpu_units=cpu_units,
                        ),
                        attempts=max_retries,
                        jitter_ratio=retry_jitter_ratio,
                    )

                futures[executor.submit(_submit_update_taskdef)] = ("update_code", node)
                continue

            layers = (
                []
                if packaging == "container"
                else (
                    layer_arns_resolver(
                        runtime,
                        node_layers=list(node_defn.get("layers") or []),
                        node_type=node.node_type,
                    )
                    if layer_arns_resolver
                    else []
                )
            )

            # Route through create_node_lambda so the ResourceConflict path
            # performs a FULL reconcile (code + runtime + layers + env), not a
            # code-only update. This keeps an existing node's runtime/layers in
            # sync with the desired definition on redeploy (e.g. flips a
            # mis-provisioned runtime, attaches the Powertools layer).
            def _submit_update_code(
                node: NodeConfig = node,
                s3_uri: str = s3_uri,
                runtime: str = runtime,
                layers: list[str] = layers,
                packaging: str = packaging,
                image_uri: str | None = image_uri,
                memory_mb: int | None = memory_mb,
                timeout_s: int | None = timeout_s,
                ephemeral_mb: int | None = ephemeral_mb,
                architecture: str | None = architecture,
                node_handler: str | None = node_handler,
            ) -> str:
                pkg_kwargs = (
                    {"packaging": "container", "image_uri": image_uri}
                    if packaging == "container"
                    else {}
                )
                return _create_lambda_with_retry(
                    lambda: provisioner.create_node_lambda(
                        pipeline_id,
                        node,
                        role_arn,
                        s3_uri,
                        runtime=runtime,
                        handler=node_handler,
                        architecture=architecture,
                        layer_arns=layers if layers else None,
                        extra_env=_env_for(node),
                        memory_mb=memory_mb,
                        timeout_s=timeout_s,
                        ephemeral_storage_mb=ephemeral_mb,
                        **pkg_kwargs,
                    ),
                    attempts=max_retries,
                    jitter_ratio=retry_jitter_ratio,
                )

            futures[executor.submit(_submit_update_code)] = ("update_code", node)

        for instance_id, env in diff.lambdas_to_update_config.items():
            node = node_index[instance_id]
            node_defn = step_definition((node_definitions or {}).get(node.node_type, {}), node)

            # ecs_fargate nodes have no Lambda to push env vars to. Their env
            # is baked into the task definition (identity only, never changes)
            # and their per-run config travels through the ASL context block —
            # which the config change already dirtied via the SFN hash.
            if str(node_defn.get("execution_pattern", "lambda")) in ("ecs_fargate", "aws_batch"):
                logger.info(
                    "Skipping env push for container-tier node (config flows via ASL)",
                    extra={"pipeline_id": pipeline_id, "instance_id": instance_id},
                )
                continue

            def _submit_update_config(
                node: NodeConfig = node,
                env: dict[str, Any] = env,
            ) -> str:
                # Environment variables only. Memory and timeout are NOT pushed
                # here: a profile change routes through the code bucket instead,
                # because that is the only path that publishes a new Lambda
                # version — and a published version snapshots memory and timeout,
                # so resizing $LATEST alone would leave the ASL's qualified ARN
                # pointing at the old size.
                env_str = {k: str(v) for k, v in env.items()}
                return _create_lambda_with_retry(
                    lambda: provisioner.update_lambda_configuration(
                        pipeline_id, node, environment=env_str
                    ),
                    attempts=max_retries,
                    jitter_ratio=retry_jitter_ratio,
                )

            futures[executor.submit(_submit_update_config)] = ("update_config", node)

        # --------------------------------------------------------------
        # Wait with FIRST_EXCEPTION so in-flight futures still
        # settle (and can still register their ARNs with the tracker)
        # before we propagate the failure.
        # --------------------------------------------------------------
        done, not_done = wait(futures, return_when=FIRST_EXCEPTION)

        first_error: BaseException | None = None

        # Drain the futures that completed in the first wait pass.
        for future in done:
            op_type, node = futures[future]
            try:
                arn = future.result()
            except Exception as exc:  # noqa: BLE001 — propagate after draining
                if first_error is None:
                    first_error = exc
                logger.error(
                    "Tier 2 Lambda operation failed",
                    extra={
                        "pipeline_id": pipeline_id,
                        "instance_id": node.instance_id,
                        "op_type": op_type,
                        "error": str(exc),
                    },
                )
                continue
            lambda_arns[node.alias] = arn
            if op_type == "create":
                tracker.track("lambda", arn, delete_fn)

        # Wait for anything still in flight so their ARNs can be tracked
        # (successful creates) or their failure logged, then propagate.
        for future in not_done:
            op_type, node = futures[future]
            try:
                arn = future.result()
            except Exception as exc:  # noqa: BLE001
                if first_error is None:
                    first_error = exc
                logger.error(
                    "Tier 2 Lambda operation failed (in-flight)",
                    extra={
                        "pipeline_id": pipeline_id,
                        "instance_id": node.instance_id,
                        "op_type": op_type,
                        "error": str(exc),
                    },
                )
                continue
            lambda_arns[node.alias] = arn
            if op_type == "create":
                tracker.track("lambda", arn, delete_fn)

        if first_error is not None:
            raise DeployError(
                "PIPE_PROVISION_GENERIC",
                "tier2",
                str(first_error),
            ) from first_error

    # ------------------------------------------------------------------
    # Best-effort delete of Lambdas removed from the graph.
    # Failures are logged but must not abort the deploy because the
    # node has already been dropped from the desired state; an
    # abandoned Lambda is a cleanup concern, not a correctness one.
    # ------------------------------------------------------------------
    for instance_id, arn in diff.lambdas_to_delete.items():
        try:
            safe_delete(lambda arn=arn: provisioner._delete_lambda(arn))  # noqa: SLF001
        except Exception as exc:  # noqa: BLE001 — best-effort cleanup
            logger.warning(
                "Failed to delete removed Lambda (best-effort, ignored)",
                extra={
                    "pipeline_id": pipeline_id,
                    "instance_id": instance_id,
                    "arn": arn,
                    "error": str(exc),
                },
            )

    logger.info(
        "Tier 2 complete",
        extra={
            "pipeline_id": pipeline_id,
            "unchanged_count": len(diff.lambdas_unchanged),
            "created_count": len(diff.lambdas_to_create),
            "updated_code_count": len(diff.lambdas_to_update_code),
            "updated_config_count": len(diff.lambdas_to_update_config),
            "deleted_count": len(diff.lambdas_to_delete),
            "total_arns": len(lambda_arns),
        },
    )
    return lambda_arns
