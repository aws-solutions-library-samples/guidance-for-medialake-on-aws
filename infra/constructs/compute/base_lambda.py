"""Base Lambda construct for Media Lake.

This module provides the runtime-agnostic BaseLambdaConstruct which creates
Lambda functions with:
- Configurable runtime (via subclass hook)
- ARM64/Graviton architecture (default, cost-optimized)
- Configurable layers (via subclass hook)
- Configurable code source (via subclass hook)
- Full observability (X-Ray, structured logging, CloudWatch metrics)
- Resource profiles (API, API_PARALLEL, BACKGROUND, HEAVY)
- VPC support via vpc_config prop
- Consistent environment variables for Powertools
- Explicit log group management (prevents orphaned log groups)
- Config-driven observability (debug_mode instead of environment-name checks)

Subclasses must implement:
- _get_runtime() -> lambda_.Runtime
- _build_layers() -> list[lambda_.ILayerVersion]
- _resolve_code() -> lambda_.Code
"""

from dataclasses import dataclass, field
from typing import Literal

from aws_cdk import Duration, RemovalPolicy, Size, Stack
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_sns as sns

from constants import CloudWatch, PlatformObservability

from .._cdk import Construct
from .lambda_profiles import LambdaProfile, LambdaProfiles
from .published_version import PublishedVersion


@dataclass
class VpcConfig:
    """VPC configuration for Lambda functions.

    Attributes:
        vpc: VPC to deploy into
        subnets: Subnet selection for Lambda
        security_groups: Security groups for Lambda
    """

    vpc: ec2.IVpc
    subnets: ec2.SubnetSelection
    security_groups: list[ec2.ISecurityGroup]


@dataclass
class BaseLambdaProps:
    """Properties for BaseLambdaConstruct.

    Runtime-agnostic properties shared by all Lambda constructs.
    Subclass-specific fields (entry, code, include_shared_utilities_layer, etc.)
    belong in the subclass props dataclass.

    Attributes:
        function_name: Name of the Lambda function (without prefix)
        environment: Deployment environment (dev, staging, prod)
        metrics_namespace: CloudWatch metrics namespace
        resource_prefix: Resource prefix for SSM paths (e.g., "ml2")
        description: Function description
        profile: Resource profile (API, API_PARALLEL, BACKGROUND, HEAVY)
        handler: Handler function path (subclass sets default)
        architecture: CPU architecture (default: arm64)
        additional_layers: Additional Lambda layers to attach
        environment_variables: Additional environment variables
        vpc_config: VPC configuration for private lambdas
        log_retention: CloudWatch log retention period
        log_removal_policy: Removal policy for log group
        reserved_concurrent_executions: Reserved concurrency limit
        enable_tracing: Enable X-Ray tracing (default: True)
        service_name: Service name for Powertools (default: function_name)
        log_level: Log level for Powertools (default: INFO)
        debug_mode: Config-driven observability flag (default: False)
        execution_role: Optional pre-created execution role
        snap_start: Enable SnapStart for faster cold starts (Python 3.13+)
        provisioned_concurrent_executions: Number of pre-warmed instances (alias-based)
        alarm_topic: Where this function's error and throttle alarms publish. When
            ``None`` no alarms are created at all — see :meth:`_add_function_alarms`
            for why that is the default rather than creating actionless alarms.
    """

    function_name: str
    environment: str
    metrics_namespace: str
    resource_prefix: str
    description: str = ""
    profile: LambdaProfile = field(default_factory=lambda: LambdaProfiles.API)
    handler: str = ""  # Subclass sets default
    architecture: Literal["x86_64", "arm64"] = "arm64"
    additional_layers: list[lambda_.ILayerVersion] = field(default_factory=list)
    environment_variables: dict[str, str] = field(default_factory=dict)
    vpc_config: VpcConfig | None = None
    log_retention: logs.RetentionDays = field(
        default_factory=lambda: CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS)
    )
    log_removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    reserved_concurrent_executions: int | None = None
    #: ``/tmp`` size in MB (512–10240), or None for Lambda's 512 MB default.
    #:
    #: Only a function that WRITES to ``/tmp`` needs this. The audio ASR runner does:
    #: it downloads its whole pinned model bundle there on cold start, and a bundle over
    #: 512 MB fails on a full disk with an error naming neither the model nor the bundle.
    ephemeral_storage_mb: int | None = None
    enable_tracing: bool = True
    service_name: str | None = None
    log_level: str = "INFO"
    debug_mode: bool = False
    execution_role: iam.IRole | None = None
    snap_start: bool = False
    provisioned_concurrent_executions: int | None = None
    alarm_topic: sns.ITopic | None = None


class BaseLambdaConstruct(Construct):
    """Runtime-agnostic base Lambda construct with Media Lake defaults.

    Creates a Lambda function with:
    - Configurable runtime (via _get_runtime hook)
    - ARM64 architecture (Graviton, cost-optimized)
    - Configurable layers (via _build_layers hook)
    - Configurable code source (via _resolve_code hook)
    - X-Ray tracing enabled
    - Structured logging configured
    - CloudWatch metrics namespace set

    Subclasses MUST implement:
        - _get_runtime() -> lambda_.Runtime
        - _build_layers() -> list[lambda_.ILayerVersion]
        - _resolve_code() -> lambda_.Code

    Environment Variables (auto-configured):
        - POWERTOOLS_SERVICE_NAME: Service identifier for logs/traces
        - POWERTOOLS_LOG_LEVEL: Log level (DEBUG, INFO, WARNING, ERROR)
        - POWERTOOLS_METRICS_NAMESPACE: CloudWatch metrics namespace
        - LOG_LEVEL: Lambda ALC log level (synced with POWERTOOLS_LOG_LEVEL)
        - ENVIRONMENT: Deployment environment
        - POWERTOOLS_DEV: Controlled by debug_mode config flag
    """

    # Architecture to Lambda architecture mapping
    ARCHITECTURES = {
        "x86_64": lambda_.Architecture.X86_64,
        "arm64": lambda_.Architecture.ARM_64,
    }

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: BaseLambdaProps,
    ) -> None:
        """Initialize BaseLambdaConstruct.

        Args:
            scope: CDK scope
            construct_id: Construct ID
            props: Configuration properties
        """
        super().__init__(scope, construct_id)

        self._props = props
        self._stack = Stack.of(self)

        # Create log group FIRST (before Lambda) to prevent orphaned log groups
        # This ensures CDK manages the full lifecycle
        self._log_group = self._create_log_group()

        # Call abstract hooks for runtime-specific behavior
        base_layers = self._build_layers()

        # Build environment variables
        env_vars = self._build_environment_variables()

        # Combine base layers with additional layers
        layers = list(base_layers)
        layers.extend(props.additional_layers)

        # Resolve code source via hook
        code = self._resolve_code()

        # Get runtime via hook
        runtime = self._get_runtime()

        # Create the Lambda function with the managed log group
        self._function = self._create_function(env_vars, layers, runtime, code)

        # Alarms last: they need the function to exist, and every runtime-specific
        # subclass funnels through here, so one call covers Python, Node, container
        # and API Lambdas alike.
        self._alarms = self._add_function_alarms()

    # ------------------------------------------------------------------
    # Abstract hooks — subclasses MUST implement these
    # ------------------------------------------------------------------

    def _get_runtime(self) -> lambda_.Runtime:
        """Abstract hook — subclasses return their Lambda runtime.

        Returns:
            A valid lambda_.Runtime enum value.

        Raises:
            NotImplementedError: Always, unless overridden by subclass.
        """
        raise NotImplementedError("Subclasses must implement _get_runtime()")

    def _build_layers(self) -> list[lambda_.ILayerVersion]:
        """Abstract hook — subclasses return their base layers list.

        Returns:
            List of base layers for the runtime.

        Raises:
            NotImplementedError: Always, unless overridden by subclass.
        """
        raise NotImplementedError("Subclasses must implement _build_layers()")

    def _resolve_code(self) -> lambda_.Code:
        """Abstract hook — subclasses return their code source.

        Returns:
            A valid lambda_.Code object.

        Raises:
            NotImplementedError: Always, unless overridden by subclass.
        """
        raise NotImplementedError("Subclasses must implement _resolve_code()")

    def _is_image_package(self) -> bool:
        """Hook — return True for container-image (``PackageType=Image``) Lambdas.

        Defaults to ``False`` (zip packaging). The container subclass overrides
        this to ``True`` so :meth:`_create_function` forces ``Handler.FROM_IMAGE``
        and drops layers. We use an explicit hook rather than comparing the
        runtime against ``Runtime.FROM_IMAGE`` because jsii value objects do not
        compare equal by value under ``==``.
        """
        return False

    # ------------------------------------------------------------------
    # Shared (runtime-agnostic) methods
    # ------------------------------------------------------------------

    def _build_environment_variables(self) -> dict[str, str]:
        """Build the complete environment variables dictionary.

        Returns:
            Merged environment variables with Powertools defaults.
        """
        service_name = self._props.service_name or self._props.function_name

        # Core Powertools environment variables
        env_vars = {
            # Service identification
            "POWERTOOLS_SERVICE_NAME": service_name,
            "ENVIRONMENT": self._props.environment,
            # Logging configuration
            "POWERTOOLS_LOG_LEVEL": self._props.log_level,
            "LOG_LEVEL": self._props.log_level,  # Lambda ALC sync
            # Metrics configuration
            "POWERTOOLS_METRICS_NAMESPACE": self._props.metrics_namespace,
            # Tracing configuration (enabled by default)
            "POWERTOOLS_TRACE_DISABLED": "false" if self._props.enable_tracing else "true",
            # Never record handler return values or exceptions in X-Ray segments.
            # Responses carry presigned/signed URLs (bearer credentials until they
            # expire) and error messages can echo them; a large response also
            # overflows the 64 KB segment datagram. Traces keep timing and the
            # error flag. A function may override either via environment_variables.
            "POWERTOOLS_TRACER_CAPTURE_RESPONSE": "false",
            "POWERTOOLS_TRACER_CAPTURE_ERROR": "false",
            # Development mode — driven by debug_mode config, not environment name
            "POWERTOOLS_DEV": "true" if self._props.debug_mode else "false",
        }

        # Merge with user-provided environment variables
        # User variables take precedence
        env_vars.update(self._props.environment_variables)

        return env_vars

    def _create_function(
        self,
        env_vars: dict[str, str],
        layers: list[lambda_.ILayerVersion],
        runtime: lambda_.Runtime,
        code: lambda_.Code,
    ) -> lambda_.Function:
        """Create the Lambda function.

        Args:
            env_vars: Environment variables
            layers: Lambda layers to attach
            runtime: Lambda runtime
            code: Lambda code source

        Returns:
            The created Lambda function.
        """
        props = self._props
        profile = props.profile

        # Build function kwargs
        function_kwargs: dict = {
            "function_name": f"{props.resource_prefix}-{props.environment}-{props.function_name}",
            "runtime": runtime,
            "architecture": self.ARCHITECTURES[props.architecture],
            "handler": props.handler,
            "code": code,
            "memory_size": profile.memory_size_mb,
            "timeout": profile.timeout,
            "environment": env_vars,
            "layers": layers,
            "description": props.description or f"{props.function_name} ({profile.name})",
            # Attach the CDK-managed log group to prevent Lambda from creating its own
            "log_group": self._log_group,
        }

        # Container-image packaging: an image Lambda carries its runtime,
        # entrypoint (handler) and dependencies inside the image, so Lambda
        # rejects both a string handler and attached layers. The container
        # subclass returns ``Runtime.FROM_IMAGE`` from ``_get_runtime()`` and
        # ``Code.from_ecr_image(...)`` from ``_resolve_code()``; here we swap the
        # handler to ``FROM_IMAGE`` and drop the layers so the zip path (any
        # non-image runtime) is left byte-for-byte unchanged.
        is_image_function = self._is_image_package()
        if is_image_function:
            function_kwargs["handler"] = lambda_.Handler.FROM_IMAGE
            function_kwargs.pop("layers", None)

        # Add execution role if specified
        if props.execution_role:
            function_kwargs["role"] = props.execution_role

        # Add tracing if enabled
        if props.enable_tracing:
            function_kwargs["tracing"] = lambda_.Tracing.ACTIVE

        # Add reserved concurrency if specified
        if props.reserved_concurrent_executions is not None:
            function_kwargs["reserved_concurrent_executions"] = props.reserved_concurrent_executions
        elif profile.reserved_concurrent_executions is not None:
            function_kwargs["reserved_concurrent_executions"] = (
                profile.reserved_concurrent_executions
            )

        # Ephemeral storage, when the function actually writes to /tmp. Left absent
        # otherwise so every existing function's template is byte-for-byte unchanged —
        # setting it to Lambda's own 512 MB default would still show as a diff.
        if props.ephemeral_storage_mb is not None:
            function_kwargs["ephemeral_storage_size"] = Size.mebibytes(props.ephemeral_storage_mb)

        # Add VPC configuration if specified
        if props.vpc_config:
            function_kwargs["vpc"] = props.vpc_config.vpc
            function_kwargs["vpc_subnets"] = props.vpc_config.subnets
            function_kwargs["security_groups"] = props.vpc_config.security_groups

        has_provisioned = (
            props.provisioned_concurrent_executions is not None
            and props.provisioned_concurrent_executions > 0
        )

        fn = lambda_.Function(self, "Function", **function_kwargs)

        # SnapStart and Provisioned Concurrency are mutually exclusive on AWS.
        # Provisioned Concurrency already eliminates cold starts, so SnapStart
        # is redundant when provisioned concurrency is enabled.
        cfn_function = fn.node.default_child
        if (
            props.snap_start
            and not has_provisioned
            and not is_image_function
            and cfn_function is not None
        ):
            cfn_function.add_property_override(  # type: ignore[attr-defined]
                "SnapStart", {"ApplyOn": "PublishedVersions"}
            )

        # Provisioned concurrency (pre-warmed instances) runs on the ``live`` alias,
        # which points at a version published at deploy time by
        # ``Custom::LambdaPublishedVersion`` (``published_version.py``).
        #
        # Not ``fn.current_version``: CDK names that Version with a hash that, for a
        # layer imported by ARN, includes the process-global ``Runtime.ALL`` list, so
        # an unrelated ``custom_resources.Provider`` anywhere in the app moves it.
        # CloudFormation then creates a Version for an unchanged function and Lambda
        # refuses ("A version for this Lambda function exists"), rolling the stack
        # back. ``PublishVersion`` instead returns the existing version when nothing
        # changed, so an unchanged upgrade publishes nothing and the alias stays put.
        if has_provisioned:
            self._published_version: PublishedVersion | None = PublishedVersion(
                self,
                "PublishedVersion",
                function=fn,
                resource_prefix=props.resource_prefix,
                environment=props.environment,
                metrics_namespace=props.metrics_namespace,
                alarm_topic=props.alarm_topic,
            )
            self._alias = lambda_.Alias(
                self,
                "LiveAlias",
                alias_name="live",
                version=self._published_version.version,
                provisioned_concurrent_executions=props.provisioned_concurrent_executions,
            )
        else:
            self._published_version = None
            self._alias = None

        return fn

    def _add_function_alarms(self) -> list[cloudwatch.Alarm]:
        """Alarm on this function's own errors and throttles.

        **Why the alarm lives here rather than in a central construct.** The platform
        needed a per-domain Lambda error alarm and two attempts to build one from a
        function-name pattern were rejected by CloudWatch at deploy time: ``SEARCH`` is
        not permitted on an alarm, and Metrics Insights — the supported way for one
        alarm to span many series — has no ``LIKE`` or wildcard in its ``WHERE``. There
        is no third mechanism, so no single alarm can watch "every Lambda whose name
        starts with this prefix" (see :mod:`constructs.core.service_metrics`).

        Creating the alarm where the function is created dissolves that problem instead
        of working around it. There is nothing to enumerate, so nothing can go stale: a
        function added tomorrow is alarmed the moment it is defined, because being
        defined is what creates the alarm. It also attributes better than the domain
        rollup ever could — the alarm names the function, not the domain it belongs to.

        **No topic means no alarm.** The repo already contained an alarm with no action
        wired, which notifies nobody and is indistinguishable from having no alarm while
        looking like coverage. Rather than create that, a function whose factory was
        given no topic gets no alarms — visibly absent instead of quietly inert. Unit
        tests that build a construct standalone therefore synthesize no alarms, which is
        also why adding this did not perturb existing template assertions.

        Alarms attach to the function, never to the ``live`` alias. A provisioned-
        concurrency function has both, and an alias alarm carries a different
        ``Resource`` dimension — so alarming on the alias would silently exclude
        invocations that did not route through it.
        """
        props = self._props
        if props.alarm_topic is None:
            return []

        function_name = f"{props.resource_prefix}-{props.environment}-{props.function_name}"
        period = Duration.seconds(PlatformObservability.SERVICE_ALARM_PERIOD_SECONDS)

        alarms = [
            self._alarm(
                "ErrorsAlarm",
                alarm_name=f"{function_name}-errors",
                description=(
                    f"{function_name} is failing. Open Platform > Observability to see "
                    "what changed at the same time, and check the failed-message inbox "
                    "for work this dropped."
                ),
                metric=self._function.metric_errors(period=period, statistic="Sum"),
                threshold=PlatformObservability.LAMBDA_ERROR_THRESHOLD,
            ),
            self._alarm(
                "ThrottlesAlarm",
                alarm_name=f"{function_name}-throttles",
                description=(
                    f"{function_name} is being throttled — work was refused, not merely "
                    "slowed. Concurrency limits do not recover on their own."
                ),
                metric=self._function.metric_throttles(period=period, statistic="Sum"),
                threshold=PlatformObservability.LAMBDA_THROTTLE_THRESHOLD,
            ),
        ]
        return alarms

    def _alarm(
        self,
        construct_id: str,
        *,
        alarm_name: str,
        description: str,
        metric: cloudwatch.IMetric,
        threshold: float,
    ) -> cloudwatch.Alarm:
        """One alarm on this function, wired to the platform topic.

        ``treat_missing_data=NOT_BREACHING`` because both metrics are counts and Lambda
        publishes no datapoint for a period with no invocations. Breaching on missing
        data would alarm continuously on every idle function, of which a deployment has
        many. The absence of errors genuinely is the healthy state here — the opposite
        of the health composer's reasoning, where an absent datapoint means "no
        evidence" precisely because it is being used to infer that a service *is*
        working.
        """
        alarm = cloudwatch.Alarm(
            self,
            construct_id,
            alarm_name=alarm_name,
            alarm_description=description,
            metric=metric,
            threshold=threshold,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            evaluation_periods=PlatformObservability.LAMBDA_ERROR_EVALUATION_PERIODS,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        alarm.add_alarm_action(cloudwatch_actions.SnsAction(self._props.alarm_topic))
        return alarm

    def _create_log_group(self) -> logs.LogGroup:
        """Create CloudWatch log group with configured retention.

        Creates the log group BEFORE the Lambda function to ensure CDK
        manages its full lifecycle. This prevents orphaned log groups
        that cause deployment failures on subsequent deploys.

        Returns:
            The created log group.
        """
        props = self._props
        function_name = f"{props.resource_prefix}-{props.environment}-{props.function_name}"

        return logs.LogGroup(
            self,
            "LogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=props.log_retention,
            removal_policy=props.log_removal_policy,
        )

    @property
    def function(self) -> lambda_.Function:
        """Get the Lambda function."""
        return self._function

    @property
    def alias(self) -> lambda_.Alias | None:
        """Get the Lambda alias (if provisioned concurrency is configured)."""
        return self._alias

    @property
    def alarms(self) -> list[cloudwatch.Alarm]:
        """The error and throttle alarms on this function, empty if no topic was set."""
        return list(self._alarms)

    @property
    def invocable(self) -> lambda_.IFunction:
        """Get the best invocation target (alias if available, otherwise function).

        When provisioned concurrency is configured, the alias should be used
        as the invocation target to route traffic to pre-warmed instances.
        """
        return self._alias if self._alias is not None else self._function

    @property
    def function_arn(self) -> str:
        """Get the Lambda function ARN."""
        return self._function.function_arn

    @property
    def function_name(self) -> str:
        """Get the Lambda function name."""
        return self._function.function_name

    @property
    def role(self) -> iam.IRole:
        """Get the Lambda execution role."""
        role = self._function.role
        if role is None:
            raise ValueError("Lambda function role is not available")
        return role

    @property
    def log_group(self) -> logs.LogGroup:
        """Get the CloudWatch log group."""
        return self._log_group

    def grant_invoke(self, grantee: iam.IGrantable) -> iam.Grant:
        """Grant invoke permissions to a principal.

        Args:
            grantee: Principal to grant invoke permissions to

        Returns:
            Grant object
        """
        return self._function.grant_invoke(grantee)

    def add_to_role_policy(self, statement: iam.PolicyStatement) -> None:
        """Add a policy statement to the Lambda execution role.

        Args:
            statement: IAM policy statement to add
        """
        self._function.add_to_role_policy(statement)

    def add_environment(self, key: str, value: str) -> None:
        """Add an environment variable to the function.

        Args:
            key: Environment variable name
            value: Environment variable value
        """
        self._function.add_environment(key, value)
