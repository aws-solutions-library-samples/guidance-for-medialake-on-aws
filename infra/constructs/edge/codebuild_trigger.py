"""CDK construct for triggering CodeBuild projects during deployment.

This module provides a custom resource that triggers CodeBuild projects
and waits for them to complete, ensuring layers are built before
dependent stacks deploy.

Two waiting modes:

- **Synchronous** (default): one Lambda starts the build and polls it to
  completion inside a single invocation. Simple, but Lambda's 900 s ceiling is a
  hard ceiling on the BUILD too — a build that runs longer fails the deploy with
  "Timed out waiting for build …; last known status IN_PROGRESS" even though the
  build itself is healthy and will go on to succeed.
- **Asynchronous** (``wait_timeout_minutes`` set): the CDK Provider framework's
  is-complete waiter. One small Lambda starts the build, a second reports
  whether it has finished, and the framework re-invokes the second on an
  interval until it is done. The wait is bounded by the framework's state
  machine (1 hour) instead of by a Lambda timeout, so builds may exceed 15
  minutes. Use this for anything that runs ``docker build``.

"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import CustomResource, Duration, RemovalPolicy, Stack
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs

from constants import BuildPlaceholders, CloudWatch, Lambda, is_unresolved_cdk_token

from .._cdk import Construct
from ..compute.custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)

#: Ceiling on the asynchronous wait. The CDK Provider framework caps
#: ``total_timeout`` at 1 hour, and it raises at synth if asked for more.
ASYNC_WAIT_MAX_MINUTES = 60

#: How often the framework re-invokes the is-complete handler. Builds take
#: minutes, so this barely affects detection latency while keeping
#: ``BatchGetBuilds`` call volume low across the ~30 triggers a deploy runs in
#: parallel.
ASYNC_QUERY_INTERVAL_SECONDS = 30

#: Timeout for both Lambdas in asynchronous mode. Neither waits on the build:
#: one calls ``StartBuild``, the other makes a single ``BatchGetBuilds`` call.
ASYNC_HANDLER_TIMEOUT_MINUTES = 2


@dataclass
class CodeBuildTriggerProps:
    """Properties for CodeBuildTriggerConstruct.

    Attributes:
        project_name: Name of the CodeBuild project to trigger
        environment: Deployment environment
        resource_prefix: Resource prefix for naming (default: mlake)
        timeout_minutes: Maximum time to wait for the build when polling
            synchronously (default: 15). Ignored when ``wait_timeout_minutes``
            is set, because the wait then happens outside the Lambda.
        wait_timeout_minutes: When set, wait for the build asynchronously via the
            Provider framework's is-complete waiter, for up to this many minutes
            (max :data:`ASYNC_WAIT_MAX_MINUTES`). Required for any build that can
            exceed Lambda's 15-minute ceiling — notably ``docker build`` projects.
            Set it ABOVE the CodeBuild project's own ``TimeoutInMinutes`` so the
            build's timeout is what fails a genuinely stuck build; a waiter that
            expires first reports "timed out" for a build that was still running.
        log_retention: CloudWatch log retention period (default: from CloudWatch.DEFAULT_RETENTION_DAYS)
        source_hash: Optional hash of the source asset; when it changes CloudFormation
            treats the custom resource as updated and re-triggers the build.
    """

    project_name: str
    environment: str
    resource_prefix: str
    timeout_minutes: int = 15

    def __post_init__(self) -> None:
        # Lambda's hard ceiling is 900 s, and this value becomes the trigger function's
        # timeout — so 16+ is not a slow build, it is a stack that rolls back mid-deploy
        # with "Value '1500' at 'timeout' failed to satisfy constraint". Caught here at
        # synth because the failure is otherwise a CloudFormation rollback that also
        # cancels every sibling trigger's update.
        if not 1 <= self.timeout_minutes <= 15:
            raise ValueError(
                f"timeout_minutes must be 1..15 (Lambda's 900 s ceiling); "
                f"got {self.timeout_minutes}"
            )
        # The Provider framework rejects a total_timeout above 1 hour, and it does so
        # from inside jsii where the message does not name this prop. Fail here instead,
        # naming it.
        if self.wait_timeout_minutes is not None and not (
            1 <= self.wait_timeout_minutes <= ASYNC_WAIT_MAX_MINUTES
        ):
            raise ValueError(
                f"wait_timeout_minutes must be 1..{ASYNC_WAIT_MAX_MINUTES} "
                f"(the Provider framework's total_timeout ceiling); "
                f"got {self.wait_timeout_minutes}"
            )

    log_retention: logs.RetentionDays | None = None
    source_hash: str | None = None
    wait_timeout_minutes: int | None = None
    #: Passed to StartBuild as PLAINTEXT ``environmentVariablesOverride``.
    environment_variables: dict[str, str] | None = None
    #: ``bucket/key`` of an S3 source to build instead of the project's own.
    source_location: str | None = None
    #: Extra resource properties the handler ignores — labels for operators reading
    #: the stack, and change-detection inputs.
    extra_properties: dict[str, str] | None = None
    #: SSM parameter names the build must have written. After the build succeeds the
    #: trigger reads each one and fails when it is missing or still starts with a
    #: :attr:`BuildPlaceholders.FORBIDDEN_PREFIXES` value. More can be added later with
    #: :meth:`CodeBuildTriggerConstruct.require_written`.
    postcondition_parameters: list[str] | None = None


def _project_role_policies(scope: Construct, project_name: str) -> list[Construct]:
    """The DefaultPolicy of the role of each project in ``scope``'s stack named ``project_name``.

    Matched by the project's own ``project_name`` (the same token the caller passed), and
    only policies in the same stack: a dependency on another stack's policy would add a
    stack dependency, which can cycle.
    """
    stack = Stack.of(scope)
    policies: list[Construct] = []
    for node in stack.node.find_all():
        if not isinstance(node, codebuild.Project) or node.project_name != project_name:
            continue
        role = node.role
        policy = role.node.try_find_child("DefaultPolicy") if role is not None else None
        if policy is not None and Stack.of(policy) is stack:
            policies.append(policy)
    return policies


class CodeBuildTriggerConstruct(Construct):
    """CDK construct that triggers a CodeBuild project during deployment.

    Uses a custom resource to start a CodeBuild build and wait for completion.
    This ensures the layer is built before dependent resources are created.

    Set ``wait_timeout_minutes`` for builds that can exceed Lambda's 15-minute
    ceiling; see the module docstring for the difference between the two waiting
    modes.

    Each instance is only a ``CustomResource``. The Lambdas and the Provider that
    serve it are shared by every trigger in the stack with the same waiting mode
    and timeouts (see :class:`SharedCodeBuildTriggerProvider`): the handler code is
    identical for every build and reads ``ProjectName`` from the resource
    properties, so a Lambda, a role, a Provider and (async) a poller and a waiter
    state machine per build were pure duplication — 56 trigger roles across the
    app, 32 of them in LayerBuildStack alone.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: CodeBuildTriggerProps,
    ) -> None:
        super().__init__(scope, construct_id)

        self._props = props
        self._async_wait = props.wait_timeout_minutes is not None

        shared = SharedCodeBuildTriggerProvider.of(self, props)
        grant = shared.grant_project(props.project_name)

        # Build properties — include source_hash so CloudFormation detects
        # source changes and re-triggers the build (Update event).
        cr_properties: dict[str, str] = {
            "ProjectName": props.project_name,
            "Environment": props.environment,
        }
        if props.source_hash:
            cr_properties["SourceHash"] = props.source_hash
        cr_properties_any: dict = {**(props.extra_properties or {}), **cr_properties}
        if props.environment_variables:
            cr_properties_any["EnvironmentVariables"] = dict(props.environment_variables)
        if props.source_location:
            cr_properties_any["SourceLocation"] = props.source_location

        # Construct id "Build" (formerly "Resource") on purpose. CloudFormation
        # rejects a ServiceToken change on an existing custom resource, so moving to
        # the shared provider needs a new logical id: the new resource is created
        # (starting one build) and the old one is deleted through its old provider,
        # whose Delete is a no-op.
        self._resource = CustomResource(
            self,
            "Build",
            service_token=shared.service_token,
            removal_policy=RemovalPolicy.DESTROY,
            properties=cr_properties_any,
        )
        if grant is not None:
            self._resource.node.add_dependency(grant)
        # A project's role carries its source-asset read and log grants in its
        # DefaultPolicy, and a change to the source asset rewrites that policy in the
        # same deployment. A build started before the policy update cannot download its
        # new source (DOWNLOAD_SOURCE AccessDenied, seen on OnnxRuntimeStack) or write its
        # logs (seen on ConnectorBuildStack), and the stack rolls back. Every trigger
        # waits for its project's role policy.
        for policy in _project_role_policies(self, props.project_name):
            self._resource.node.add_dependency(policy)

        self._postconditions: list[str] = []
        self._shared = shared
        if props.postcondition_parameters:
            self.require_written(props.postcondition_parameters)

    def require_written(self, parameter_names: list[str]) -> None:
        """Fail the trigger unless the build has written each of ``parameter_names``.

        After the build succeeds the handler reads each parameter and fails the custom
        resource when one is missing or still starts with a
        ``BuildPlaceholders.FORBIDDEN_PREFIXES`` value. Rendered only when there is at
        least one name, so a trigger without postconditions keeps its old properties and
        is not re-triggered by this feature.
        """
        for name in parameter_names:
            if name not in self._postconditions:
                self._postconditions.append(name)
        if not self._postconditions:
            return
        cfn = self._resource.node.default_child
        cfn.add_property_override("PostconditionParameters", list(self._postconditions))  # type: ignore[union-attr]
        cfn.add_property_override(  # type: ignore[union-attr]
            "PlaceholderPrefixes", list(BuildPlaceholders.FORBIDDEN_PREFIXES)
        )
        self._shared.grant_parameter_read()

    @property
    def postcondition_parameters(self) -> list[str]:
        """The SSM parameter names this trigger checks after the build."""
        return list(self._postconditions)

    @property
    def resource(self) -> CustomResource:
        """The custom resource that starts (and waits for) this build."""
        return self._resource

    @staticmethod
    def _trigger_function_name(
        project_name: str,
        max_length: int = 64,
        *,
        suffix: str = "cb-trigger",
    ) -> str:
        """Build a trigger Lambda name: ``{project_name}-{suffix}``.

        Used with the stack name as ``project_name`` for the shared handlers. The
        stem already carries the ``{resource_prefix}-{environment}-`` prefix, so
        suffixing keeps the prefix-leading naming invariant. If the result exceeds
        Lambda's 64-char limit, the name is truncated and a deterministic 4-hex-char
        hash suffix is appended (mirroring ``ResourceNames.safe_name``) so truncated
        names stay unique.

        When ``project_name`` is an unresolved CDK token, the name is returned
        untruncated — slicing would corrupt the token placeholder. CloudFormation
        validates the resolved length at deploy time instead.
        """
        import hashlib

        full = f"{project_name}-{suffix}"
        if is_unresolved_cdk_token(project_name) or len(full) <= max_length:
            return full
        digest = hashlib.sha256(full.encode()).hexdigest()
        truncated = full[: max_length - 5].rstrip("-")
        return f"{truncated}-{digest[:4]}"

    @staticmethod
    def _get_handler_code() -> str:
        """Return the inline Lambda handler code.

        One module, three entry points, so both waiting modes share the same
        StartBuild retry and throttle classification:

        - ``handler`` — synchronous mode: start the build and poll to completion.
        - ``on_event`` — async mode: start the build and return the build id.
        - ``is_complete`` — async mode: one status check per framework poll.

        The handlers are hardened against CodeBuild API throttling. During a
        deploy, ~27 of these triggers run in parallel (one per layer), so their
        StartBuild/BatchGetBuilds calls collide and hit the account-level API
        rate limit. To keep that from failing the deploy we:

        - use an adaptive botocore retry config (client-side rate limiting +
          more attempts) instead of the default (~4 attempts, non-adaptive);
        - jitter the poll interval so the pollers desynchronize instead of
          bursting on the same 10s tick;
        - treat a throttled/transient BatchGetBuilds as "status unknown, keep
          polling" rather than a build failure (a poll error never means the
          build itself failed);
        - stop cleanly before the Lambda times out, surfacing the last known
          build status.
        """
        return '''
import json
import random
import time
import uuid
import boto3
import logging
from botocore.config import Config
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    ConnectionError as BotoConnectionError,
    ReadTimeoutError,
)

logger = logging.getLogger()
logger.setLevel(logging.INFO)

# Adaptive retries add client-side rate limiting (token bucket) and far more
# headroom than the default (~4 attempts, standard mode) that produced the
# "reached max retries: 4: BatchGetBuilds" failures during parallel deploys.
_BOTO_CONFIG = Config(
    retries={"max_attempts": 10, "mode": "adaptive"},
    connect_timeout=10,
    read_timeout=30,
)
codebuild = boto3.client("codebuild", config=_BOTO_CONFIG)
ssm = boto3.client("ssm", config=_BOTO_CONFIG)


def placeholder_violations(values, prefixes):
    """Lines naming each parameter that is missing (None) or still a placeholder."""
    prefixes = tuple(prefixes)
    out = []
    for name in sorted(values):
        value = values[name]
        if value is None:
            out.append(f"{name} (missing)")
        elif prefixes and value.startswith(prefixes):
            out.append(f"{name} = {value}")
    return out


def _read_parameter(name):
    try:
        return ssm.get_parameter(Name=name)["Parameter"]["Value"]
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "ParameterNotFound":
            return None
        raise


def _assert_postconditions(props, build_id):
    """Fail when the build left any declared SSM output missing or on its placeholder.

    A SUCCEEDED build whose outputs are still the seeded placeholders makes the deploy
    go green and the first consumer fail far away (CreateFunction rejects the layer ARN).
    """
    names = props.get("PostconditionParameters") or []
    if not names:
        return
    bad = placeholder_violations(
        {name: _read_parameter(name) for name in names},
        props.get("PlaceholderPrefixes") or [],
    )
    if bad:
        raise Exception(
            f"Build {build_id} succeeded but left its outputs missing or on the seeded "
            "placeholder: " + "; ".join(bad)
        )

# Errors that mean "try again later" rather than "the build failed".
_THROTTLE_CODES = {
    "ThrottlingException",
    "Throttling",
    "ThrottledException",
    "TooManyRequestsException",
    "RequestLimitExceeded",
    "RequestThrottledException",
    "ProvisionedThroughputExceededException",
}

# Transient transport errors worth retrying. We deliberately do NOT treat
# BotoCoreError broadly as transient: it also covers permanent failures such as
# ParamValidationError and NoCredentialsError, which must fail fast instead of
# being retried until the Lambda times out. ConnectionError is the base for
# connection resets/closed/endpoint/connect-timeout errors; ReadTimeoutError is
# a separate branch, so both are listed.
_TRANSIENT_BOTO_ERRORS = (BotoConnectionError, ReadTimeoutError)

# Poll cadence (seconds). Builds take minutes, so a slightly longer, jittered
# interval barely affects detection latency but spreads API calls out across
# all the parallel triggers.
_POLL_BASE_SECONDS = 15
_POLL_JITTER_SECONDS = 15
# Longest wait performed in a single loop step: the jittered poll sleep tops out
# at 30s (_POLL_BASE_SECONDS + _POLL_JITTER_SECONDS) and the StartBuild backoff
# tops out near 35s (min(30, ...) + up to 5s jitter).
_MAX_SINGLE_WAIT_SECONDS = 35
# Buffer kept in reserve so we return/raise before the hard Lambda timeout. It
# must exceed the longest single wait (plus one API round trip); otherwise the
# top-of-loop budget check can pass and the following sleep can overrun the hard
# deadline, killing the Lambda mid-sleep instead of raising a clean "last known
# status" timeout.
_TIME_BUFFER_MS = (_MAX_SINGLE_WAIT_SECONDS + 10) * 1000
# Consecutive poll errors tolerated before giving up (each call already retries
# internally via the adaptive config).
_MAX_CONSECUTIVE_POLL_ERRORS = 30


def _is_throttle(err):
    if isinstance(err, ClientError):
        code = err.response.get("Error", {}).get("Code", "")
        return code in _THROTTLE_CODES
    # Only connection resets / timeouts are transient; other BotoCoreErrors are
    # permanent and must propagate.
    return isinstance(err, _TRANSIENT_BOTO_ERRORS)


def _jittered_sleep():
    time.sleep(_POLL_BASE_SECONDS + random.uniform(0, _POLL_JITTER_SECONDS))


def _build_overrides(props):
    """Optional StartBuild overrides carried on the custom resource.

    ``EnvironmentVariables`` (a string map) becomes PLAINTEXT overrides, and
    ``SourceLocation`` (``bucket/key``) points the build at another S3 source — one
    project then builds several inputs (connector versions), each from its own
    trigger.
    """
    overrides = {}
    env = props.get("EnvironmentVariables") or {}
    if env:
        overrides["environmentVariablesOverride"] = [
            {"name": k, "value": str(v), "type": "PLAINTEXT"} for k, v in sorted(env.items())
        ]
    location = props.get("SourceLocation")
    if location:
        overrides["sourceTypeOverride"] = "S3"
        overrides["sourceLocationOverride"] = location
    return overrides


def _start_build_with_retry(project_name, context, idempotency_token, overrides=None):
    """Start a build, tolerating StartBuild throttling.

    idempotency_token is stable across retries within one invocation, so a
    retry after a lost response (e.g. ReadTimeoutError) returns the existing
    build instead of starting a duplicate one.
    """
    attempt = 0
    while True:
        try:
            response = codebuild.start_build(
                projectName=project_name,
                idempotencyToken=idempotency_token,
                **(overrides or {}),
            )
            return response["build"]["id"]
        except (ClientError, BotoCoreError) as e:
            if not _is_throttle(e):
                raise
            attempt += 1
            remaining_ms = context.get_remaining_time_in_millis()
            if remaining_ms < _TIME_BUFFER_MS:
                raise Exception(
                    f"Timed out starting build for {project_name} after {attempt} throttled attempts"
                )
            backoff = min(30, 2 ** min(attempt, 5)) + random.uniform(0, 5)
            logger.warning(
                f"StartBuild throttled for {project_name} (attempt {attempt}); retrying in {backoff:.1f}s"
            )
            time.sleep(backoff)


def handler(event, context):
    """Handle custom resource events."""
    logger.info(f"Event: {json.dumps(event)}")

    request_type = event["RequestType"]
    props = event["ResourceProperties"]
    project_name = props["ProjectName"]

    if request_type == "Delete":
        # Nothing to do on delete
        return {"PhysicalResourceId": event.get("PhysicalResourceId", project_name)}

    # Small initial jitter so parallel triggers don't all call StartBuild on the
    # same instant at the start of a deploy.
    time.sleep(random.uniform(0, 10))

    # Create or Update - trigger the build
    logger.info(f"Starting CodeBuild project: {project_name}")

    # Stable per-invocation token so an internal StartBuild retry (after a lost
    # response) returns the existing build instead of starting a duplicate.
    idempotency_token = str(uuid.uuid4())
    build_id = _start_build_with_retry(
        project_name, context, idempotency_token, _build_overrides(props)
    )
    logger.info(f"Started build: {build_id}")

    last_status = "UNKNOWN"
    consecutive_errors = 0

    # Poll for completion. A failed poll never means the build failed - it only
    # means we could not read status this iteration, so we keep polling.
    while True:
        if context.get_remaining_time_in_millis() < _TIME_BUFFER_MS:
            raise Exception(
                f"Timed out waiting for build {build_id}; last known status {last_status}"
            )

        try:
            builds = codebuild.batch_get_builds(ids=[build_id])
            build_list = builds.get("builds", [])
            if not build_list:
                # Transient empty response - retry.
                logger.warning(f"Empty builds response for {build_id}; retrying")
                consecutive_errors += 1
                if consecutive_errors > _MAX_CONSECUTIVE_POLL_ERRORS:
                    raise Exception(f"No build data for {build_id} after repeated polls")
                _jittered_sleep()
                continue

            consecutive_errors = 0
            build = build_list[0]
            status = build["buildStatus"]
            last_status = status
            logger.info(f"Build status: {status}")

            if status == "SUCCEEDED":
                logger.info(f"Build completed successfully: {build_id}")
                _assert_postconditions(props, build_id)
                return {
                    "PhysicalResourceId": build_id,
                    "Data": {
                        "BuildId": build_id,
                        "BuildStatus": status,
                    },
                }
            elif status in ["FAILED", "FAULT", "STOPPED", "TIMED_OUT"]:
                phase = build.get("currentPhase", "UNKNOWN")
                raise Exception(f"Build {build_id} failed with status {status} in phase {phase}")

        except (ClientError, BotoCoreError) as e:
            # Throttling / transient API errors: the build is still running,
            # we just could not check it. Back off and keep polling.
            if not _is_throttle(e):
                raise
            consecutive_errors += 1
            logger.warning(
                f"BatchGetBuilds throttled for {build_id} "
                f"(consecutive={consecutive_errors}); build still running, backing off"
            )
            if consecutive_errors > _MAX_CONSECUTIVE_POLL_ERRORS:
                raise Exception(
                    f"BatchGetBuilds throttled {consecutive_errors} times for {build_id}; giving up"
                )

        # Still in progress (or transiently throttled), wait and poll again.
        _jittered_sleep()


# ----------------------------------------------------------------------
# Asynchronous mode: the Provider framework does the waiting.
# ----------------------------------------------------------------------
_TERMINAL_FAILURES = ["FAILED", "FAULT", "STOPPED", "TIMED_OUT"]


def on_event(event, context):
    """Start the build and return immediately; the waiter tracks completion."""
    logger.info(f"Event: {json.dumps(event)}")

    props = event["ResourceProperties"]
    project_name = props["ProjectName"]

    if event["RequestType"] == "Delete":
        return {"PhysicalResourceId": event.get("PhysicalResourceId", project_name)}

    # Small initial jitter so parallel triggers don't all call StartBuild on the
    # same instant at the start of a deploy.
    time.sleep(random.uniform(0, 10))

    logger.info(f"Starting CodeBuild project: {project_name}")
    build_id = _start_build_with_retry(
        project_name, context, str(uuid.uuid4()), _build_overrides(props)
    )
    logger.info(f"Started build: {build_id}")

    # The build id IS the physical id, which is what carries it to is_complete:
    # the framework passes PhysicalResourceId on every poll.
    return {
        "PhysicalResourceId": build_id,
        "Data": {"BuildId": build_id},
    }


def is_complete(event, context):
    """One status check. The framework re-invokes this until IsComplete is true.

    Returning ``IsComplete: False`` for an unreadable status is deliberate: a
    throttled or empty BatchGetBuilds says nothing about the build, so the only
    correct move is to look again on the next poll. Raising here would fail the
    stack over a failed API call.
    """
    logger.info(f"Event: {json.dumps(event)}")

    if event["RequestType"] == "Delete":
        return {"IsComplete": True}

    build_id = event.get("PhysicalResourceId")
    if not build_id:
        raise Exception("is_complete invoked without a PhysicalResourceId (build id)")

    try:
        build_list = codebuild.batch_get_builds(ids=[build_id]).get("builds", [])
    except (ClientError, BotoCoreError) as e:
        if not _is_throttle(e):
            raise
        logger.warning(f"BatchGetBuilds throttled for {build_id}; retrying on next poll")
        return {"IsComplete": False}

    if not build_list:
        logger.warning(f"Empty builds response for {build_id}; retrying on next poll")
        return {"IsComplete": False}

    build = build_list[0]
    status = build["buildStatus"]
    logger.info(f"Build status: {status}")

    if status == "SUCCEEDED":
        logger.info(f"Build completed successfully: {build_id}")
        try:
            _assert_postconditions(event["ResourceProperties"], build_id)
        except (ClientError, BotoCoreError) as e:
            if not _is_throttle(e):
                raise
            logger.warning(f"GetParameter throttled after {build_id}; checking on next poll")
            return {"IsComplete": False}
        return {
            "IsComplete": True,
            "Data": {"BuildId": build_id, "BuildStatus": status},
        }
    if status in _TERMINAL_FAILURES:
        phase = build.get("currentPhase", "UNKNOWN")
        raise Exception(f"Build {build_id} failed with status {status} in phase {phase}")

    return {"IsComplete": False}

'''

    @property
    def build_id(self) -> str:
        """Get the build ID from the custom resource."""
        return self._resource.get_att_string("BuildId")


class SharedCodeBuildTriggerProvider(Construct):
    """The Lambdas and Provider behind every CodeBuild trigger in one stack.

    One instance per stack per (waiting mode, Lambda timeout, wait budget), created
    at the stack root on first use. Every :class:`CodeBuildTriggerConstruct` with
    the same settings points its custom resource at this service token.

    Permissions are scoped to the deployment's own projects:
    ``arn:aws:codebuild:{region}:{account}:project/{prefix}-{env}-*`` — the same
    ``{prefix}-{env}-`` naming invariant the rest of the platform relies on. A
    project whose name does not carry that prefix (or is an unresolved token, e.g.
    a CDK-generated name) gets an exact-ARN grant of its own via
    :meth:`grant_project`.

    The poller (async mode) still gets ``BatchGetBuilds`` only: a poller that could
    start a build turns a framework retry into a duplicate build.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        resource_prefix: str,
        environment: str,
        timeout_minutes: int,
        wait_timeout_minutes: int | None,
        log_retention: logs.RetentionDays,
        name_suffix: str,
    ) -> None:
        super().__init__(scope, construct_id)
        stack = Stack.of(self)
        self._async_wait = wait_timeout_minutes is not None
        self._prefix = f"{resource_prefix}-{environment}-"
        self._parameter_arn = f"arn:aws:ssm:{stack.region}:{stack.account}:parameter/{resource_prefix}/{environment}/*"
        self._parameter_read_granted = False
        self._grant_count = 0
        self._project_arn_prefix = f"arn:aws:codebuild:{stack.region}:{stack.account}:project/"
        code = lambda_.Code.from_inline(CodeBuildTriggerConstruct._get_handler_code())

        # A nested stack's ``stack_name`` is a token resolving to
        # ``{parent}-{nestedLogicalId}-{random}``, past Lambda's 64 characters and not
        # truncatable at synth. Name from the root stack's literal name and
        # the nested stack's path instead; the hash suffix keeps them unique.
        stem = stack.stack_name
        if stack.nested_stack_parent is not None:
            root = stack
            while root.nested_stack_parent is not None:
                root = root.nested_stack_parent
            stem = f"{root.stack_name}-{stack.node.path.split('/', 1)[-1].replace('/', '-')}"

        def make_function(fid: str, suffix: str, entry: str, timeout: Duration, desc: str):
            name = CodeBuildTriggerConstruct._trigger_function_name(stem, suffix=suffix)
            log_group = logs.LogGroup(
                self,
                f"{fid}LogGroup",
                log_group_name=f"/aws/lambda/{name}",
                retention=log_retention,
                removal_policy=RemovalPolicy.DESTROY,
            )
            return lambda_.Function(
                self,
                fid,
                function_name=name,
                runtime=lambda_.Runtime.PYTHON_3_13,
                handler=entry,
                code=code,
                timeout=timeout,
                memory_size=Lambda.Memory.API_LIGHT,
                description=desc,
                log_group=log_group,
            )

        # In async mode the handler only starts the build, so it does not need the
        # caller's wait budget — the waiting is the state machine's job.
        self.handler = make_function(
            "Handler",
            f"cb-trigger{name_suffix}",
            "index.on_event" if self._async_wait else "index.handler",
            Duration.minutes(
                ASYNC_HANDLER_TIMEOUT_MINUTES if self._async_wait else timeout_minutes
            ),
            f"Starts this stack's CodeBuild projects during deployment ({stack.stack_name})",
        )
        self.handler.add_to_role_policy(
            iam.PolicyStatement(
                sid="StartOwnProjects",
                actions=["codebuild:StartBuild", "codebuild:BatchGetBuilds"],
                resources=[f"{self._project_arn_prefix}{self._prefix}*"],
            )
        )

        self.poll_handler: lambda_.Function | None = None
        if self._async_wait:
            self.poll_handler = make_function(
                "PollHandler",
                f"cb-poll{name_suffix}",
                "index.is_complete",
                Duration.minutes(ASYNC_HANDLER_TIMEOUT_MINUTES),
                f"Reports whether this stack's CodeBuild builds have finished ({stack.stack_name})",
            )
            self.poll_handler.add_to_role_policy(
                iam.PolicyStatement(
                    sid="PollOwnProjects",
                    actions=["codebuild:BatchGetBuilds"],
                    resources=[f"{self._project_arn_prefix}{self._prefix}*"],
                )
            )

        self._provider = CustomResourceProvider(
            self,
            "Provider",
            props=CustomResourceProviderProps(
                handler=self.handler,
                is_complete_handler=self.poll_handler,
                log_retention=log_retention,
                query_interval=(ASYNC_QUERY_INTERVAL_SECONDS if self._async_wait else None),
                total_timeout=(wait_timeout_minutes * 60 if wait_timeout_minutes else None),
            ),
        )

    @classmethod
    def of(cls, scope: Construct, props: CodeBuildTriggerProps) -> SharedCodeBuildTriggerProvider:
        """The stack's shared provider for these settings, created on first use."""
        stack = Stack.of(scope)
        if props.wait_timeout_minutes is not None:
            key, name_suffix = (
                f"Async{props.wait_timeout_minutes}",
                f"-async{props.wait_timeout_minutes}",
            )
        else:
            key = f"Sync{props.timeout_minutes}"
            name_suffix = "" if props.timeout_minutes == 15 else f"-{props.timeout_minutes}m"
        construct_id = f"SharedCodeBuildTrigger{key}"
        existing = stack.node.try_find_child(construct_id)
        if existing is not None:
            return existing  # type: ignore[return-value]
        return cls(
            stack,
            construct_id,
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            timeout_minutes=props.timeout_minutes,
            wait_timeout_minutes=props.wait_timeout_minutes,
            log_retention=props.log_retention
            or CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS),
            name_suffix=name_suffix,
        )

    @property
    def service_token(self) -> str:
        return self._provider.service_token

    def grant_parameter_read(self) -> None:
        """Let the Lambda that sees SUCCEEDED read the deployment's own SSM parameters.

        Synchronous mode: the one handler. Asynchronous mode: only the poller, which is
        the entry point that observes the finished build. Read-only and scoped to
        ``/{prefix}/{env}/*``, the namespace every build output is written under.
        Added once per provider, on the first trigger that declares postconditions.
        """
        if self._parameter_read_granted:
            return
        self._parameter_read_granted = True
        reader = self.poll_handler if self.poll_handler is not None else self.handler
        reader.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadBuildOutputs",
                actions=["ssm:GetParameter"],
                resources=[self._parameter_arn],
            )
        )

    def grant_project(self, project_name: str) -> iam.Policy | None:
        """Grant access to a project the prefix statement does not cover.

        Returns the policy, which the caller's custom resource must depend on, or
        ``None`` when the prefix statement already covers the project. The grant is a
        standalone ``AWS::IAM::Policy`` rather than a statement on the functions'
        default policies: those are dependencies of the shared handler, so a
        reference to one trigger's project there would make every trigger in the
        stack wait for that project — and cycle if the project depends on another
        trigger.
        """
        name = _static_project_name(self, project_name)
        if name is not None and name.startswith(self._prefix):
            return None
        self._grant_count += 1
        arn = f"{self._project_arn_prefix}{project_name}"
        policy = iam.Policy(
            self,
            f"ProjectGrant{self._grant_count}",
            statements=[
                iam.PolicyStatement(
                    actions=["codebuild:StartBuild", "codebuild:BatchGetBuilds"],
                    resources=[arn],
                )
            ],
        )
        policy.attach_to_role(self.handler.role)  # type: ignore[arg-type]
        if self.poll_handler is not None:
            poll_policy = iam.Policy(
                self,
                f"ProjectPollGrant{self._grant_count}",
                statements=[
                    iam.PolicyStatement(actions=["codebuild:BatchGetBuilds"], resources=[arn])
                ],
            )
            poll_policy.attach_to_role(self.poll_handler.role)  # type: ignore[arg-type]
            policy.node.add_dependency(poll_policy)
        return policy


def _static_project_name(scope: Construct, project_name: str) -> str | None:
    """The literal name behind ``project_name``, or ``None`` if there is none.

    Callers pass ``project.project_name``, which is always a ``Ref`` token even when
    the project was given an explicit name. When the token is a ``Ref`` to a
    ``CfnProject`` in the same stack with a literal ``name``, return that name, so
    the prefix-scoped statement can be trusted to cover it. Anything else (a
    CDK-generated name, a cross-stack import) returns ``None`` and gets an exact
    grant.
    """
    if not is_unresolved_cdk_token(project_name):
        return project_name
    stack = Stack.of(scope)
    resolved = stack.resolve(project_name)
    if not (isinstance(resolved, dict) and set(resolved) == {"Ref"}):
        return None
    for node in stack.node.find_all():
        if (
            isinstance(node, codebuild.CfnProject)
            and Stack.of(node) is stack
            and stack.resolve(node.logical_id) == resolved["Ref"]
        ):
            name = node.name
            return name if isinstance(name, str) and not is_unresolved_cdk_token(name) else None
    return None
