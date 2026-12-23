"""LambdaFactory — centralized Lambda creation with shared defaults.

Provides a single entry point for creating API, worker, public, and custom
Lambda functions with consistent environment injection and layer guards.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from aws_cdk import Duration
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_ecr as ecr
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_sns as sns

from constants import CloudWatch, EnvVars, EventsV2
from constructs.core.private_access import (
    grant_network_interface_access,
    import_core_lambda_sg,
    import_core_vpc,
    private_deployment,
)

from .._cdk import Construct
from .api_lambda import ApiLambdaConstruct, ApiLambdaProps
from .base_lambda import BaseLambdaProps, VpcConfig
from .container_lambda import ContainerLambdaConstruct, ContainerLambdaProps
from .lambda_profiles import LambdaProfile, LambdaProfiles
from .lambda_settings import LambdaSettings
from .node_lambda import NodeLambdaConstruct, NodeLambdaProps
from .platform_api_address import factory_api_address
from .python_lambda import PythonLambdaConstruct, PythonLambdaProps
from .shared_function_role import shared_function_role

if TYPE_CHECKING:
    from config.models.merged_models import LambdaConfig, MergedConfig


@dataclass
class LambdaFactoryProps:
    """Properties for LambdaFactory."""

    environment: str
    resource_prefix: str
    event_bus_name: str
    metrics_namespace: str = "MediaLake"
    vpc: ec2.IVpc | None = None
    lambda_sg: ec2.ISecurityGroup | None = None
    log_retention: logs.RetentionDays = field(
        default_factory=lambda: CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS)
    )

    #: Turn per-function error and throttle alarms off for this stack. Defaults to on:
    #: an unalarmed Lambda is the gap this factory now closes, so opting out has to be
    #: a decision somebody wrote down rather than the default nobody noticed.
    enable_function_alarms: bool = True

    # Satellite-aware environment variables
    # When set, these are injected into all Lambdas created by this factory.
    # Only set for services that need satellite awareness:
    # Config, Connector, Pipeline, Storage, Asset, Models.
    satellite_regions_endpoint: str | None = None
    primary_region: str | None = None
    primary_account: str | None = None

    #: Inject ``EVENT_BUS_ARN`` (the EventsV2 bus) into every function, which is what
    #: switches the publishers onto EventsV2. On by default wherever the Region offers
    #: EventsV2; the ARN is read from the SSM parameter DataPlaneStack writes (or taken
    #: from the bus itself inside DataPlaneStack). Turn it off only for a stack that
    #: deploys before DataPlaneStack and publishes nothing — its functions then keep
    #: the classic transport, which the V2 bridge makes equivalent.
    events_v2: bool = True


# BaseLambdaConstruct always attaches Powertools + shared-utils = 2 layers.
_BASE_LAYER_COUNT = 2
_MAX_LAMBDA_LAYERS = 5

# Profiles whose functions belong to the ``api`` provisioned-concurrency category.
_API_PROFILE_NAMES = frozenset({"api", "api_parallel", "api_max"})


class LambdaFactory(Construct):
    """Factory for creating Lambda functions with shared defaults."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: LambdaFactoryProps,
        config: MergedConfig | None = None,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        self._config = config
        self._alarm_topic: sns.ITopic | None = None
        self._event_bus_arn: str | None = None
        self._event_bus_arn_resolved = False
        self._private_api_vpc: VpcConfig | None = None

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    @property
    def alarm_topic(self) -> sns.ITopic | None:
        """The platform alarm topic, imported once and shared by every function here.

        Resolved lazily and memoised because each import creates its own SSM lookup
        and imported-topic construct — the factory builds up to a dozen functions per
        stack, and doing this per function would put a dozen redundant dynamic
        references in every template.

        The factory imports it itself rather than making ~20 stacks pass it in. That is
        a deliberate trade: threading a prop through every stack would have been more
        explicit, but it also means a stack that forgets gets silently unalarmed
        Lambdas, which is the failure this whole change exists to remove. SSM rather
        than a cross-stack reference for the usual reason — see
        :func:`constructs.core.managed_queue.import_alarm_topic`.
        """
        if not self._props.enable_function_alarms:
            return None
        if self._alarm_topic is None:
            from constructs.core.managed_queue import import_alarm_topic

            self._alarm_topic = import_alarm_topic(
                self,
                "FunctionAlarmTopic",
                resource_prefix=self._props.resource_prefix,
                environment=self._props.environment,
            )
        return self._alarm_topic

    def _apply_factory_defaults(self, props: BaseLambdaProps) -> BaseLambdaProps:
        """Apply factory-wide and config-driven defaults to a function's props.

        Two kinds of default land here. The alarm topic is factory-wide and applies
        whether or not a config was supplied, so it is set before the config guard
        below — a function created by a factory with no ``MergedConfig`` must still be
        alarmed. Concurrency settings are applied there too, because they come from the
        environment's registered :class:`LambdaSettings` when no config is passed.
        Everything after the guard is config-driven observability.

        Args:
            props: Lambda props to apply defaults to.

        Returns:
            The same props object with defaults applied.
        """
        if props.alarm_topic is None:
            props.alarm_topic = self.alarm_topic

        self._apply_concurrency_settings(props)

        if self._config is None:
            return props

        lambda_cfg = self._config.infrastructure.lambda_config

        # Apply config-driven observability defaults
        props.log_level = lambda_cfg.log_level
        props.debug_mode = lambda_cfg.debug_mode
        props.enable_tracing = lambda_cfg.enable_tracing
        props.metrics_namespace = lambda_cfg.metrics_namespace
        props.log_retention = CloudWatch.days_to_retention(lambda_cfg.log_retention_days)

        # Apply cold start optimization defaults from config
        # SnapStart: enable for all Python Lambdas when config says so
        if lambda_cfg.snap_start and not props.snap_start:
            props.snap_start = True

        return props

    def _lambda_settings(self) -> LambdaConfig | None:
        """This environment's Lambda settings: the passed config, else the registered ones."""
        if self._config is not None:
            return self._config.infrastructure.lambda_config
        return LambdaSettings.find(self, self._props.resource_prefix, self._props.environment)

    def _apply_concurrency_settings(self, props: BaseLambdaProps) -> None:
        """Apply provisioned and reserved concurrency from the Lambda settings.

        Args:
            props: Lambda props, modified in place.
        """
        lambda_cfg = self._lambda_settings()
        if lambda_cfg is None:
            return

        # Provisioned concurrency, resolved per function from the config hierarchy
        # (function > category > default). A value set in code is kept.
        # ApiLambdaProps leaves the profile unset to mean the API profile.
        profile_name = props.profile.name if props.profile is not None else "api"
        category = "api" if profile_name in _API_PROFILE_NAMES else None
        if props.provisioned_concurrent_executions is None:
            provisioned = lambda_cfg.provisioned_concurrency.resolve(props.function_name, category)
            if provisioned > 0:
                props.provisioned_concurrent_executions = provisioned

        # Reserved concurrency, resolved from the config hierarchy with the value set
        # in code as one of its levels (function > code > category > default). The
        # result is written to the props alone, where it outranks the profile, and
        # the profile's own value is cleared so "no reservation" also holds.
        in_code = props.reserved_concurrent_executions
        if in_code is None and props.profile is not None:
            in_code = props.profile.reserved_concurrent_executions
        props.reserved_concurrent_executions = lambda_cfg.reserved_concurrency.resolve(
            props.function_name, category, in_code
        )
        if props.profile is not None and props.profile.reserved_concurrent_executions is not None:
            props.profile = dataclasses.replace(props.profile, reserved_concurrent_executions=None)

    @property
    def event_bus_arn(self) -> str | None:
        """The EventsV2 bus ARN for ``EVENT_BUS_ARN``, or ``None`` (classic transport).

        Memoised for the same reason as :attr:`alarm_topic`: one SSM template
        parameter per stack, not one per function.
        """
        if not self._event_bus_arn_resolved:
            self._event_bus_arn_resolved = True
            if self._props.events_v2:
                from constructs.data.eventsv2 import v2_bus_arn_for

                self._event_bus_arn = v2_bus_arn_for(
                    self,
                    resource_prefix=self._props.resource_prefix,
                    environment=self._props.environment,
                )
        return self._event_bus_arn

    def _inject_env(
        self, environment_variables: dict[str, str], *, publishes_events: bool = True
    ) -> dict[str, str]:
        for injected in ("EVENT_BUS_NAME", EventsV2.ENV_BUS_ARN):
            if injected in environment_variables:
                raise ValueError(
                    f"{injected} must not be set in environment_variables — "
                    "it is injected automatically by LambdaFactory"
                )
        env = {
            "ENVIRONMENT": self._props.environment,
            **environment_variables,
        }
        if publishes_events:
            env = {"EVENT_BUS_NAME": self._props.event_bus_name, **env}
            if self.event_bus_arn is not None:
                env[EventsV2.ENV_BUS_ARN] = self.event_bus_arn

        # Inject satellite-aware env vars when configured
        if self._props.satellite_regions_endpoint is not None:
            env.setdefault("SATELLITE_REGIONS_ENDPOINT", self._props.satellite_regions_endpoint)
        if self._props.primary_region is not None:
            env.setdefault("PRIMARY_REGION", self._props.primary_region)
        if self._props.primary_account is not None:
            env.setdefault("PRIMARY_ACCOUNT_ID", self._props.primary_account)

        # The shared API's address, so the function can read release flags. A stack
        # that passed one keeps it. None in a private deployment, so this never moves
        # a function into the VPC (constructs.compute.platform_api_address).
        if EnvVars.PLATFORM_API_BASE_URL not in env:
            address = factory_api_address(
                self,
                resource_prefix=self._props.resource_prefix,
                environment=self._props.environment,
            )
            if address is not None:
                env[EnvVars.PLATFORM_API_BASE_URL] = address

        return env

    def _build_vpc_config(self) -> VpcConfig:
        """Build VPC configuration from factory props.

        Returns:
            VpcConfig with private subnets and the factory's security group.

        Raises:
            ValueError: If vpc or lambda_sg is not set on LambdaFactoryProps.
        """
        if self._props.vpc is None or self._props.lambda_sg is None:
            raise ValueError(
                "vpc and lambda_sg must be set on LambdaFactoryProps "
                "to create VPC-attached functions"
            )
        return VpcConfig(
            vpc=self._props.vpc,
            subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS),
            security_groups=[self._props.lambda_sg],
        )

    def _vpc_config_for(
        self, vpc: bool, env: dict[str, str], execution_role: iam.IRole | None = None
    ) -> VpcConfig | None:
        """The VPC attachment for one function, or ``None`` to leave it outside.

        ``vpc=True`` is the function's own need (OpenSearch, Neptune). The second
        reason is the environment's: with ``network.private_deployment`` on, the shared REST
        API answers only through the ``execute-api`` endpoint in the VPC, so every
        function that is handed the API's URL (``EnvVars.API_ADDRESS_ENV_KEYS``) is
        attached too. Decided here, once, so that a stack cannot forget it.

        A stack with no VPC functions of its own gives the factory no VPC. The
        factory then imports the core VPC and Lambda security group itself, from the
        SSM parameters CoreStack writes, and memoises them.
        """
        if vpc:
            return self._build_vpc_config()
        if not EnvVars.API_ADDRESS_ENV_KEYS.intersection(env):
            return None
        if not private_deployment(
            resource_prefix=self._props.resource_prefix, environment=self._props.environment
        ):
            return None
        # A function that brings its own role needs the network-interface policy on it.
        grant_network_interface_access(execution_role)
        if self._props.vpc is not None and self._props.lambda_sg is not None:
            return self._build_vpc_config()
        if self._private_api_vpc is None:
            self._private_api_vpc = VpcConfig(
                vpc=import_core_vpc(
                    self,
                    "PrivateApiVpc",
                    resource_prefix=self._props.resource_prefix,
                    environment=self._props.environment,
                ),
                subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS),
                security_groups=[
                    import_core_lambda_sg(
                        self,
                        "PrivateApiLambdaSg",
                        resource_prefix=self._props.resource_prefix,
                        environment=self._props.environment,
                    )
                ],
            )
        return self._private_api_vpc

    def _resolve_profile(
        self,
        profile: LambdaProfile | None,
        memory_size_mb: int | None,
        timeout: Duration | None,
        reserved_concurrent_executions: int | None = None,
    ) -> LambdaProfile:
        """Resolve a LambdaProfile from explicit profile and/or overrides.

        Args:
            profile: Base profile to start from (optional).
            memory_size_mb: Override memory size in MB (optional).
            timeout: Override timeout duration (optional).
            reserved_concurrent_executions: Override concurrency limit (optional).

        Returns:
            Resolved LambdaProfile.

        Raises:
            ValueError: If neither profile nor both memory_size_mb and timeout are provided.
        """
        if profile is not None:
            if memory_size_mb is not None or timeout is not None:
                return LambdaProfiles.custom(
                    name=f"{profile.name}-custom",
                    memory_size_mb=memory_size_mb or profile.memory_size_mb,
                    timeout_seconds=int((timeout or profile.timeout).to_seconds()),
                    description=profile.description,
                    reserved_concurrent_executions=(
                        reserved_concurrent_executions or profile.reserved_concurrent_executions
                    ),
                )
            return profile
        if memory_size_mb is not None and timeout is not None:
            return LambdaProfiles.custom(
                name="custom",
                memory_size_mb=memory_size_mb,
                timeout_seconds=int(timeout.to_seconds()),
                description="Custom profile",
                reserved_concurrent_executions=reserved_concurrent_executions,
            )
        raise ValueError("Either 'profile' or both 'memory_size_mb' and 'timeout' must be provided")

    @staticmethod
    def _layer_guard(layers_extra: list) -> None:
        if len(layers_extra) > _MAX_LAMBDA_LAYERS - _BASE_LAYER_COUNT:
            raise ValueError(
                f"Too many extra layers ({len(layers_extra)}). "
                f"Base construct uses {_BASE_LAYER_COUNT} layers; "
                f"Lambda limit is {_MAX_LAMBDA_LAYERS}. "
                f"Max extra layers: {_MAX_LAMBDA_LAYERS - _BASE_LAYER_COUNT}."
            )

    @staticmethod
    def _node_layer_guard(layers_extra: list, include_powertools_layer: bool = True) -> None:
        """Enforce Node.js layer count limit.

        Node.js base layers: 1 (Powertools TS) when included, 0 when excluded.
        Total layers (base + extra) must never exceed 5.

        Args:
            layers_extra: Additional layers to attach.
            include_powertools_layer: Whether Powertools TS layer is included.

        Raises:
            ValueError: If the total layer count would exceed 5.
        """
        base_count = 1 if include_powertools_layer else 0
        max_extra = _MAX_LAMBDA_LAYERS - base_count
        if len(layers_extra) > max_extra:
            raise ValueError(
                f"Too many extra layers ({len(layers_extra)}). "
                f"Node.js base layers: {base_count} "
                f"({'Powertools TS' if include_powertools_layer else 'none'}); "
                f"Lambda limit is {_MAX_LAMBDA_LAYERS}. "
                f"Max extra layers: {max_extra}."
            )

    # ------------------------------------------------------------------
    # Public factory methods — Python
    # ------------------------------------------------------------------

    def role_class(self, permission_class: str, *, vpc: bool = False) -> iam.Role:
        """A shared execution role for one permission class of this stack's functions.

        Pass it as ``execution_role=`` to put several functions on one role. Read the
        rules in :mod:`constructs.compute.shared_function_role` before adding a
        function to a class: the role holds the union of its members' grants.
        """
        return shared_function_role(self, permission_class, vpc=vpc)

    def api_function(
        self,
        construct_id: str,
        *,
        entry: str,
        resource_path: str,
        rest_api,
        authorizer_id: str,
        environment_variables: dict[str, str] | None = None,
        domain_layer: lambda_.ILayerVersion | None = None,
        layers_extra: list | None = None,
        execution_role: iam.IRole | None = None,
        description: str = "",
        handler: str = "handler.handler",
        exclude: list[str] | None = None,
        snap_start: bool = True,
        provisioned_concurrent_executions: int | None = None,
        vpc: bool = False,
        profile: LambdaProfile | None = None,
        function_name: str | None = None,
        parent_resource=None,
        root_methods: tuple[str, ...] | None = None,
    ) -> ApiLambdaConstruct:
        """``root_methods`` limits the methods on ``/{resource_path}`` itself (``None``
        = all five; see ``ApiLambdaConstruct.mount_routes``). ``profile`` overrides the standard default (512 MB, ~0.29 vCPU). Most API
        handlers do not need it; one that fans work out across threads — parallel
        AWS reads — does, because Lambda allocates CPU with memory and a fraction
        of a vCPU makes the fan-out run nearly serially no matter how wide it is.

        ``resource_path`` may be nested (``"models/runtime"``); the function is then
        mounted at the nested resource and its proxy, and ``function_name`` is
        required because ``{resource_path}-api`` is not a valid function name.
        ``parent_resource`` is the existing resource for the leading segments when
        another stack owns them (see :class:`ApiLambdaProps`).
        """
        if function_name is None and "/" in resource_path.strip("/"):
            raise ValueError(
                f"api_function({construct_id!r}): a nested resource_path "
                f"{resource_path!r} needs an explicit function_name"
            )
        extras = list(layers_extra or [])
        if domain_layer is not None:
            extras.insert(0, domain_layer)
        self._layer_guard(extras)
        env = self._inject_env(environment_variables or {})
        vpc_config = self._vpc_config_for(vpc, env, execution_role)

        props = ApiLambdaProps(
            function_name=function_name or f"{resource_path}-api",
            entry=entry,
            environment=self._props.environment,
            metrics_namespace=self._props.metrics_namespace,
            resource_path=resource_path,
            rest_api=rest_api,
            parent_resource=parent_resource,
            authorizer_id=authorizer_id,
            description=description,
            additional_layers=extras,
            environment_variables=env,
            log_retention=self._props.log_retention,
            resource_prefix=self._props.resource_prefix,
            execution_role=execution_role,
            handler=handler,
            exclude=exclude or [],
            snap_start=snap_start,
            provisioned_concurrent_executions=provisioned_concurrent_executions,
            vpc_config=vpc_config,
            profile=profile,
            root_methods=root_methods,
        )
        self._apply_factory_defaults(props)
        return ApiLambdaConstruct(self, construct_id, props=props)

    def worker_function(
        self,
        construct_id: str,
        *,
        entry: str,
        function_name: str | None = None,
        environment_variables: dict[str, str] | None = None,
        domain_layer: lambda_.ILayerVersion | None = None,
        layers_extra: list | None = None,
        execution_role: iam.IRole | None = None,
        profile: LambdaProfile = LambdaProfiles.BACKGROUND,
        description: str = "",
        handler: str = "handler.handler",
        reserved_concurrent_executions: int | None = None,
        log_retention: logs.RetentionDays | None = None,
        exclude: list[str] | None = None,
        vpc: bool = False,
        include_shared_utilities_layer: bool = True,
        code: lambda_.Code | None = None,
        snap_start: bool = False,
        publishes_events: bool = True,
    ) -> PythonLambdaConstruct:
        """Create a background worker function.

        ``publishes_events=False`` omits ``EVENT_BUS_NAME`` and ``EVENT_BUS_ARN`` for a
        function that publishes nothing and whose environment is near Lambda's 4 KB
        limit (the agents gateway interceptor). A publish added later fails loudly on
        the missing variable instead of silently using the classic bus.
        """
        extras = list(layers_extra or [])
        if domain_layer is not None:
            extras.insert(0, domain_layer)
        self._layer_guard(extras)
        env = self._inject_env(environment_variables or {}, publishes_events=publishes_events)
        vpc_config = self._vpc_config_for(vpc, env, execution_role)

        props = PythonLambdaProps(
            function_name=function_name or construct_id.lower().replace(" ", "-"),
            entry=entry,
            environment=self._props.environment,
            metrics_namespace=self._props.metrics_namespace,
            resource_prefix=self._props.resource_prefix,
            description=description,
            profile=profile,
            handler=handler,
            additional_layers=extras,
            environment_variables=env,
            log_retention=log_retention or self._props.log_retention,
            execution_role=execution_role,
            reserved_concurrent_executions=reserved_concurrent_executions,
            exclude=exclude or [],
            vpc_config=vpc_config,
            include_shared_utilities_layer=include_shared_utilities_layer,
            code=code,
            snap_start=snap_start,
        )
        self._apply_factory_defaults(props)
        return PythonLambdaConstruct(self, construct_id, props=props)

    def public_function(
        self,
        construct_id: str,
        *,
        entry: str,
        function_name: str | None = None,
        environment_variables: dict[str, str] | None = None,
        domain_layer: lambda_.ILayerVersion | None = None,
        layers_extra: list | None = None,
        execution_role: iam.IRole | None = None,
        profile: LambdaProfile = LambdaProfiles.API,
        description: str = "",
        handler: str = "handler.handler",
        include_shared_utilities_layer: bool = False,
        exclude: list[str] | None = None,
        vpc: bool = False,
        snap_start: bool = False,
    ) -> PythonLambdaConstruct:
        """Create a Lambda without shared-utils layer by default.

        Use for Cognito triggers, standalone utilities, or any Lambda that
        doesn't need the shared-utilities layer. Optionally attach to VPC
        with ``vpc=True``.
        """
        extras = list(layers_extra or [])
        if domain_layer is not None:
            extras.insert(0, domain_layer)
        self._layer_guard(extras)
        env = self._inject_env(environment_variables or {})
        vpc_config = self._vpc_config_for(vpc, env, execution_role)

        props = PythonLambdaProps(
            function_name=function_name or construct_id.lower().replace(" ", "-"),
            entry=entry,
            environment=self._props.environment,
            metrics_namespace=self._props.metrics_namespace,
            resource_prefix=self._props.resource_prefix,
            description=description,
            profile=profile,
            handler=handler,
            additional_layers=extras,
            environment_variables=env,
            log_retention=self._props.log_retention,
            execution_role=execution_role,
            include_shared_utilities_layer=include_shared_utilities_layer,
            exclude=exclude or [],
            vpc_config=vpc_config,
            snap_start=snap_start,
        )
        self._apply_factory_defaults(props)
        return PythonLambdaConstruct(self, construct_id, props=props)

    def custom_function(
        self,
        construct_id: str,
        *,
        entry: str,
        function_name: str | None = None,
        environment_variables: dict[str, str] | None = None,
        domain_layer: lambda_.ILayerVersion | None = None,
        layers_extra: list | None = None,
        execution_role: iam.IRole | None = None,
        profile: LambdaProfile | None = None,
        memory_size_mb: int | None = None,
        timeout: Duration | None = None,
        vpc: bool = False,
        description: str = "",
        handler: str = "handler.handler",
        include_shared_utilities_layer: bool = True,
        reserved_concurrent_executions: int | None = None,
        log_retention: logs.RetentionDays | None = None,
        exclude: list[str] | None = None,
        code: lambda_.Code | None = None,
        snap_start: bool = True,
    ) -> PythonLambdaConstruct:
        """Create a Python Lambda with full profile customization.

        Allows specifying a base profile with optional memory/timeout overrides,
        or providing explicit memory_size_mb and timeout for a fully custom profile.

        Args:
            construct_id: CDK construct ID.
            entry: Path to Lambda handler code.
            function_name: Optional function name override.
            environment_variables: Additional environment variables.
            layers_extra: Additional Lambda layers.
            execution_role: Optional IAM execution role.
            profile: Base profile (optional — see resolution logic below).
            memory_size_mb: Override memory in MB (optional).
            timeout: Override timeout duration (optional).
            vpc: Whether to attach to VPC.
            description: Lambda description.
            handler: Handler path (default: handler.handler).
            include_shared_utilities_layer: Whether to include shared-utils layer.
            reserved_concurrent_executions: Optional concurrency limit.
            log_retention: Optional log retention override.
            exclude: Glob patterns to exclude from Code.from_asset().
            code: Optional pre-built Code asset (overrides entry).

        Returns:
            PythonLambdaConstruct

        Raises:
            ValueError: If neither profile nor both memory_size_mb and timeout
                are provided.

        Profile resolution:
            1. If ``profile`` is provided, use it as the base. If ``memory_size_mb``
               or ``timeout`` are also provided, they override individual fields.
            2. If ``profile`` is None but both ``memory_size_mb`` and ``timeout``
               are provided, create a fully custom profile.
            3. Otherwise, raise ``ValueError``.
        """
        resolved_profile = self._resolve_profile(
            profile, memory_size_mb, timeout, reserved_concurrent_executions
        )

        extras = list(layers_extra or [])
        if domain_layer is not None:
            extras.insert(0, domain_layer)
        self._layer_guard(extras)
        env = self._inject_env(environment_variables or {})
        vpc_config = self._vpc_config_for(vpc, env, execution_role)

        props = PythonLambdaProps(
            function_name=function_name or construct_id.lower().replace(" ", "-"),
            entry=entry,
            environment=self._props.environment,
            metrics_namespace=self._props.metrics_namespace,
            resource_prefix=self._props.resource_prefix,
            description=description,
            profile=resolved_profile,
            handler=handler,
            additional_layers=extras,
            environment_variables=env,
            log_retention=log_retention or self._props.log_retention,
            execution_role=execution_role,
            reserved_concurrent_executions=reserved_concurrent_executions,
            exclude=exclude or [],
            vpc_config=vpc_config,
            include_shared_utilities_layer=include_shared_utilities_layer,
            code=code,
            snap_start=snap_start,
        )
        self._apply_factory_defaults(props)
        return PythonLambdaConstruct(self, construct_id, props=props)

    # ------------------------------------------------------------------
    # Public factory methods — Container image
    # ------------------------------------------------------------------

    def container_function(
        self,
        construct_id: str,
        *,
        repository: ecr.IRepository,
        image_tag: str,
        function_name: str | None = None,
        environment_variables: dict[str, str] | None = None,
        execution_role: iam.IRole | None = None,
        profile: LambdaProfile = LambdaProfiles.HEAVY,
        memory_size_mb: int | None = None,
        timeout: Duration | None = None,
        vpc: bool = False,
        description: str = "",
        image_command: list[str] | None = None,
        image_entrypoint: list[str] | None = None,
        image_working_directory: str | None = None,
        reserved_concurrent_executions: int | None = None,
        ephemeral_storage_mb: int | None = None,
        log_retention: logs.RetentionDays | None = None,
    ) -> ContainerLambdaConstruct:
        """Create a container-image Lambda from a CodeBuild-published ECR image.

        Use for heavy nodes/functions whose dependencies don't fit the zip +
        layer model (e.g. LibreOffice office→PDF, headless-WebGL 3D thumbnail
        rendering). The image is built by a separate CodeBuild project and
        pushed to ``repository`` under a semantic-version ``image_tag``; this
        method only references it. **Nothing is built locally** — no
        ``DockerImageAsset`` / local ``docker build``.

        The function inherits the factory's env injection, log group,
        observability, VPC and profile handling. Defaults to the ``HEAVY``
        profile (4096 MB / 15 min) since container Lambdas are typically used
        for heavy processing; override with ``profile`` or ``memory_size_mb`` /
        ``timeout``.

        Callers MUST ensure the image exists before the function is created —
        wire a dependency on the image build (e.g. the ``CodeBuildTriggerConstruct``
        that pushes the image), exactly as ``AgentsService`` does for the
        interface-agent runtime.

        Args:
            construct_id: CDK construct ID.
            repository: ECR repository holding the pre-built image.
            image_tag: Semantic-version tag (or digest) to deploy.
            function_name: Optional function name override.
            environment_variables: Additional environment variables.
            execution_role: Optional IAM execution role.
            profile: Base profile (default ``HEAVY``).
            memory_size_mb: Optional memory override (MB).
            ephemeral_storage_mb: Optional ``/tmp`` size (512-10240 MB). Needed only by
                a function that writes there — e.g. one downloading a model bundle
                larger than Lambda's 512 MB default.
            timeout: Optional timeout override.
            vpc: Whether to attach to the factory VPC.
            description: Function description.
            image_command: Optional container CMD override.
            image_entrypoint: Optional container ENTRYPOINT override.
            image_working_directory: Optional container WORKDIR override.
            reserved_concurrent_executions: Optional concurrency limit.
            log_retention: Optional log retention override.

        Returns:
            ContainerLambdaConstruct
        """
        resolved_profile = self._resolve_profile(
            profile, memory_size_mb, timeout, reserved_concurrent_executions
        )
        env = self._inject_env(environment_variables or {})
        vpc_config = self._vpc_config_for(vpc, env, execution_role)

        props = ContainerLambdaProps(
            function_name=function_name or construct_id.lower().replace(" ", "-"),
            environment=self._props.environment,
            metrics_namespace=self._props.metrics_namespace,
            resource_prefix=self._props.resource_prefix,
            description=description,
            profile=resolved_profile,
            environment_variables=env,
            log_retention=log_retention or self._props.log_retention,
            execution_role=execution_role,
            reserved_concurrent_executions=reserved_concurrent_executions,
            ephemeral_storage_mb=ephemeral_storage_mb,
            vpc_config=vpc_config,
            repository=repository,
            image_tag=image_tag,
            image_command=image_command,
            image_entrypoint=image_entrypoint,
            image_working_directory=image_working_directory,
        )
        self._apply_factory_defaults(props)
        # Config may flip snap_start on; image functions can never use it.
        props.snap_start = False
        return ContainerLambdaConstruct(self, construct_id, props=props)

    # ------------------------------------------------------------------
    # Node.js factory methods
    # ------------------------------------------------------------------

    def node_api_function(
        self,
        construct_id: str,
        *,
        artifact_bucket: s3.IBucket,
        artifact_key: str,
        resource_path: str,
        rest_api,
        authorizer_id: str,
        environment_variables: dict[str, str] | None = None,
        layers_extra: list | None = None,
        execution_role: iam.IRole | None = None,
        description: str = "",
        handler: str = "index.handler",
        include_powertools_layer: bool = True,
        service_name: str | None = None,
        vpc: bool = False,
    ) -> ApiLambdaConstruct:
        """Create a Node.js API Lambda wrapped in ApiLambdaConstruct.

        Creates a NodeLambdaConstruct first, then passes it to
        ApiLambdaConstruct via the ``lambda_construct`` kwarg.
        """
        extras = layers_extra or []
        self._node_layer_guard(extras, include_powertools_layer)
        env = self._inject_env(environment_variables or {})
        vpc_config = self._vpc_config_for(vpc, env, execution_role)

        node_props = NodeLambdaProps(
            function_name=f"{resource_path}-api",
            artifact_bucket=artifact_bucket,
            artifact_key=artifact_key,
            environment=self._props.environment,
            metrics_namespace=self._props.metrics_namespace,
            resource_prefix=self._props.resource_prefix,
            description=description or f"Node.js API handler for /{resource_path}",
            handler=handler,
            additional_layers=extras,
            environment_variables=env,
            log_retention=self._props.log_retention,
            execution_role=execution_role,
            include_powertools_layer=include_powertools_layer,
            service_name=service_name or f"{resource_path}-api",
            vpc_config=vpc_config,
        )
        self._apply_factory_defaults(node_props)

        node_lambda = NodeLambdaConstruct(self, f"{construct_id}NodeFn", props=node_props)

        api_props = ApiLambdaProps(
            resource_path=resource_path,
            rest_api=rest_api,
            authorizer_id=authorizer_id,
        )

        return ApiLambdaConstruct(self, construct_id, props=api_props, lambda_construct=node_lambda)

    def node_worker_function(
        self,
        construct_id: str,
        *,
        artifact_bucket: s3.IBucket,
        artifact_key: str,
        function_name: str | None = None,
        environment_variables: dict[str, str] | None = None,
        layers_extra: list | None = None,
        execution_role: iam.IRole | None = None,
        profile: LambdaProfile = LambdaProfiles.BACKGROUND,
        description: str = "",
        handler: str = "index.handler",
        include_powertools_layer: bool = True,
        reserved_concurrent_executions: int | None = None,
        log_retention: logs.RetentionDays | None = None,
        service_name: str | None = None,
        vpc: bool = False,
    ) -> NodeLambdaConstruct:
        """Create a Node.js worker Lambda with BACKGROUND profile."""
        extras = layers_extra or []
        self._node_layer_guard(extras, include_powertools_layer)
        env = self._inject_env(environment_variables or {})
        vpc_config = self._vpc_config_for(vpc, env, execution_role)

        props = NodeLambdaProps(
            function_name=function_name or construct_id.lower().replace(" ", "-"),
            artifact_bucket=artifact_bucket,
            artifact_key=artifact_key,
            environment=self._props.environment,
            metrics_namespace=self._props.metrics_namespace,
            resource_prefix=self._props.resource_prefix,
            description=description,
            profile=profile,
            handler=handler,
            additional_layers=extras,
            environment_variables=env,
            log_retention=log_retention or self._props.log_retention,
            execution_role=execution_role,
            include_powertools_layer=include_powertools_layer,
            reserved_concurrent_executions=reserved_concurrent_executions,
            vpc_config=vpc_config,
            service_name=service_name,
        )
        self._apply_factory_defaults(props)
        return NodeLambdaConstruct(self, construct_id, props=props)

    def node_custom_function(
        self,
        construct_id: str,
        *,
        artifact_bucket: s3.IBucket,
        artifact_key: str,
        function_name: str | None = None,
        environment_variables: dict[str, str] | None = None,
        layers_extra: list | None = None,
        execution_role: iam.IRole | None = None,
        profile: LambdaProfile | None = None,
        memory_size_mb: int | None = None,
        timeout: Duration | None = None,
        vpc: bool = False,
        description: str = "",
        handler: str = "index.handler",
        include_powertools_layer: bool = True,
        reserved_concurrent_executions: int | None = None,
        log_retention: logs.RetentionDays | None = None,
        service_name: str | None = None,
    ) -> NodeLambdaConstruct:
        """Create a Node.js Lambda with full profile customization.

        Allows specifying a base profile with optional memory/timeout overrides,
        or providing explicit memory_size_mb and timeout for a fully custom profile.

        Args:
            construct_id: CDK construct ID.
            artifact_bucket: S3 bucket containing the Node.js artifact.
            artifact_key: S3 key for the Node.js artifact zip.
            function_name: Optional function name override.
            environment_variables: Additional environment variables.
            layers_extra: Additional Lambda layers.
            execution_role: Optional IAM execution role.
            profile: Base profile (optional — see resolution logic below).
            memory_size_mb: Override memory in MB (optional).
            timeout: Override timeout duration (optional).
            vpc: Whether to attach to VPC.
            description: Lambda description.
            handler: Handler path (default: index.handler).
            include_powertools_layer: Whether to include Powertools TS layer.
            reserved_concurrent_executions: Optional concurrency limit.
            log_retention: Optional log retention override.
            service_name: Service name for Powertools.

        Returns:
            NodeLambdaConstruct

        Raises:
            ValueError: If neither profile nor both memory_size_mb and timeout
                are provided.

        Profile resolution:
            1. If ``profile`` is provided, use it as the base. If ``memory_size_mb``
               or ``timeout`` are also provided, they override individual fields.
            2. If ``profile`` is None but both ``memory_size_mb`` and ``timeout``
               are provided, create a fully custom profile.
            3. Otherwise, raise ``ValueError``.
        """
        resolved_profile = self._resolve_profile(
            profile, memory_size_mb, timeout, reserved_concurrent_executions
        )

        extras = layers_extra or []
        self._node_layer_guard(extras, include_powertools_layer)
        env = self._inject_env(environment_variables or {})
        vpc_config = self._vpc_config_for(vpc, env, execution_role)

        props = NodeLambdaProps(
            function_name=function_name or construct_id.lower().replace(" ", "-"),
            artifact_bucket=artifact_bucket,
            artifact_key=artifact_key,
            environment=self._props.environment,
            metrics_namespace=self._props.metrics_namespace,
            resource_prefix=self._props.resource_prefix,
            description=description,
            profile=resolved_profile,
            handler=handler,
            additional_layers=extras,
            environment_variables=env,
            log_retention=log_retention or self._props.log_retention,
            execution_role=execution_role,
            include_powertools_layer=include_powertools_layer,
            reserved_concurrent_executions=reserved_concurrent_executions,
            vpc_config=vpc_config,
            service_name=service_name,
        )
        self._apply_factory_defaults(props)
        return NodeLambdaConstruct(self, construct_id, props=props)
