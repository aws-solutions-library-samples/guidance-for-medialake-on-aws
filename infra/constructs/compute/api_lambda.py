"""API Lambda construct with REST API Gateway proxy integration.

This module provides constructs for API Lambda functions:
- One Lambda per root resource
- Proxy integration ({proxy+}) for all sub-resources
- Automatic CORS configuration
- API Gateway integration with authorization
- X-Origin-Verify validation support for CloudFront integration
- Runtime-agnostic: accepts any BaseLambdaConstruct subclass

Usage (new — pre-built lambda_construct):
    node_lambda = NodeLambdaConstruct(self, "NodeFn", props=node_props)
    api_lambda = ApiLambdaConstruct(
        self,
        "AssetsApi",
        props=ApiLambdaProps(resource_path="assets", rest_api=api),
        lambda_construct=node_lambda,
    )

Usage (backward-compatible — creates PythonLambdaConstruct internally):
    api_lambda = ApiLambdaConstruct(
        self,
        "AssetsApi",
        props=ApiLambdaProps(
            function_name="assets-api",
            entry="backend/src/assets/api",
            environment="dev",
            resource_path="assets",
            rest_api=api,
        ),
    )
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from aws_cdk import Duration, RemovalPolicy
from aws_cdk import aws_apigateway as apigw
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_secretsmanager as secretsmanager
from aws_cdk import aws_sns as sns

from constants import ApiGateway, CloudWatch

from .._cdk import Construct
from .base_lambda import BaseLambdaConstruct, VpcConfig
from .lambda_profiles import LambdaProfile, LambdaProfiles


def apply_custom_authorization(method: apigw.Method, authorizer: apigw.IAuthorizer) -> None:
    """Apply custom authorization to an API Gateway method.

    Sets authorization_type and authorizer_id directly on the L1 CfnMethod
    resource. This is the reliable pattern for cross-stack authorizer sharing
    where the L2 authorizer construct lives in a different stack.

    Args:
        method: The API Gateway method to apply authorization to
        authorizer: The custom authorizer to use
    """
    cfn_method = method.node.default_child
    if cfn_method is not None:
        cfn_method.authorization_type = "CUSTOM"  # type: ignore[attr-defined]
        cfn_method.authorizer_id = authorizer.authorizer_id  # type: ignore[attr-defined]


@dataclass
class CorsConfig:
    """CORS configuration for API endpoints.

    Attributes:
        allow_origins: Allowed origins (default: ["*"])
        allow_methods: Allowed HTTP methods
        allow_headers: Allowed headers
        allow_credentials: Whether to allow credentials
        max_age: Preflight cache duration
    """

    allow_origins: list[str] = field(default_factory=lambda: ["*"])
    allow_methods: list[str] = field(
        default_factory=lambda: ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
    )
    allow_headers: list[str] = field(
        default_factory=lambda: [
            "Content-Type",
            "Authorization",
            "X-Api-Key",
            "X-Amz-Date",
            "X-Amz-Security-Token",
            "X-Correlation-Id",
            "X-Tenant-Id",
        ]
    )
    allow_credentials: bool = False
    max_age: Duration = field(default_factory=lambda: Duration.hours(1))


@dataclass
class ApiLambdaProps:
    """Properties for ApiLambdaConstruct.

    Contains API-Gateway-specific fields plus backward-compatible Lambda
    creation fields. When a pre-built ``lambda_construct`` is passed to
    ``ApiLambdaConstruct``, only the API-Gateway fields are used. When no
    ``lambda_construct`` is provided, the Lambda creation fields are used
    to create a ``PythonLambdaConstruct`` internally for backward
    compatibility.

    API-Gateway-specific attributes:
        resource_path: Resource path. Usually one root segment ("assets",
            "collections"); a nested path ("models/runtime") mounts the function at
            ``/models/runtime`` + ``/models/runtime/{proxy+}``, reusing (or creating)
            the leading segments — see :attr:`parent_resource`.
        parent_resource: An EXISTING resource standing for the leading segments of a
            nested ``resource_path`` (its ``path`` must equal them). Required when
            those segments are owned by another stack: API Gateway refuses a second
            sibling of the same name, so the child must attach to the imported
            resource rather than create its own.
        rest_api: REST API to attach to (optional — creates routes only)
        authorizer: Optional L2 authorizer for the routes
        authorizer_id: L1 authorizer ID from SSM (preferred over authorizer)
        cors_config: CORS configuration (default allows all origins)
        api_key_required: Whether API key is required
        throttling_rate_limit: Requests per second limit
        throttling_burst_limit: Burst capacity
        x_origin_verify_secret: X-Origin-Verify secret for CloudFront validation
        enable_origin_verify: Whether to enable X-Origin-Verify validation

    Backward-compatible Lambda creation attributes (used only when no
    ``lambda_construct`` is provided):
        function_name: Name of the Lambda function
        entry: Path to Lambda source directory
        environment: Deployment environment
        metrics_namespace: CloudWatch metrics namespace
        resource_prefix: Resource prefix for SSM paths
        description: Function description
        profile: Resource profile
        handler: Handler function path
        architecture: CPU architecture
        additional_layers: Additional Lambda layers
        environment_variables: Additional environment variables
        vpc_config: VPC configuration for private lambdas
        log_retention: CloudWatch log retention period
        log_removal_policy: Removal policy for log group
        reserved_concurrent_executions: Reserved concurrency limit
        enable_tracing: Enable X-Ray tracing
        service_name: Service name for Powertools
        log_level: Log level for Powertools
        debug_mode: Config-driven observability flag
        execution_role: Optional pre-created execution role
        exclude: Files to exclude from the asset bundle
    """

    # --- API Gateway fields (always used) ---
    resource_path: str = ""  # Required — root resource path, or a nested one ("a/b")
    #: Methods on the root resource ``/{resource_path}`` itself. ``None`` = all five.
    #: An empty tuple leaves the root to another function (see ``mount_routes``).
    root_methods: tuple[str, ...] | None = None
    rest_api: apigw.IRestApi | None = None
    parent_resource: apigw.IResource | None = None
    authorizer: apigw.IAuthorizer | None = None
    authorizer_id: str | None = None
    cors_config: CorsConfig = field(default_factory=CorsConfig)
    api_key_required: bool = False
    throttling_rate_limit: int = 1000
    throttling_burst_limit: int = 2000
    x_origin_verify_secret: secretsmanager.ISecret | None = None
    enable_origin_verify: bool = True

    # --- Backward-compatible Lambda creation fields ---
    # Used only when no lambda_construct is provided to ApiLambdaConstruct.
    function_name: str = ""
    entry: str = ""
    environment: str = ""
    metrics_namespace: str = "MediaLake"
    resource_prefix: str = ""
    description: str = ""
    profile: LambdaProfile | None = None
    handler: str = "handler.handler"
    architecture: Literal["x86_64", "arm64"] = "arm64"
    additional_layers: list[lambda_.ILayerVersion] = field(default_factory=list)
    environment_variables: dict[str, str] = field(default_factory=dict)
    vpc_config: VpcConfig | None = None
    log_retention: logs.RetentionDays = field(
        default_factory=lambda: CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS)
    )
    log_removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    reserved_concurrent_executions: int | None = None
    enable_tracing: bool = True
    service_name: str | None = None
    log_level: str = "INFO"
    debug_mode: bool = False
    execution_role: iam.IRole | None = None
    exclude: list[str] = field(default_factory=list)
    snap_start: bool = False
    provisioned_concurrent_executions: int | None = None
    #: Where this function's error and throttle alarms publish. ``ApiLambdaProps`` is
    #: not a ``BaseLambdaProps`` subclass — it mirrors those fields by hand — so this
    #: has to be declared here as well as there, and forwarded in ``__init__``.
    alarm_topic: sns.ITopic | None = None


class ApiLambdaConstruct(Construct):
    """Lambda function for API Gateway proxy integration.

    Creates:
    - Lambda function (pre-built or PythonLambdaConstruct for backward compat)
    - API Gateway resource with proxy+ integration
    - CORS configuration
    - Method configurations for all HTTP methods

    Route Pattern:
        /{resource_path}         -> Lambda (GET, POST, PUT, PATCH, DELETE)
        /{resource_path}/{proxy+} -> Lambda (GET, POST, PUT, PATCH, DELETE)

    Runtime-agnostic usage (new):
        ```python
        node_lambda = NodeLambdaConstruct(self, "NodeFn", props=node_props)
        api = ApiLambdaConstruct(
            self, "AssetsApi",
            props=ApiLambdaProps(resource_path="assets", rest_api=api),
            lambda_construct=node_lambda,
        )
        ```

    Backward-compatible usage (creates PythonLambdaConstruct internally):
        ```python
        api = ApiLambdaConstruct(
            self, "AssetsApi",
            props=ApiLambdaProps(
                function_name="assets-api",
                entry="backend/src/assets/api",
                environment="dev",
                resource_path="assets",
                rest_api=api,
            ),
        )
        ```
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: ApiLambdaProps,
        *,
        lambda_construct: BaseLambdaConstruct | None = None,
    ) -> None:
        super().__init__(scope, construct_id)

        self._props = props

        # Validate required fields
        if not props.resource_path:
            raise ValueError("resource_path is required")
        self._segments = _resource_segments(props.resource_path)
        if props.parent_resource is not None and len(self._segments) < 2:
            raise ValueError("parent_resource needs a nested resource_path such as 'a/b'")

        if lambda_construct is not None:
            # --- Runtime-agnostic path: use pre-built lambda construct ---
            self._lambda = lambda_construct

            # Inject API-specific environment variables via add_environment()
            self._lambda.add_environment("RESOURCE_NAME", props.resource_path)

            # Add X-Origin-Verify secret ARN if provided
            if props.x_origin_verify_secret and props.enable_origin_verify:
                self._lambda.add_environment(
                    "X_ORIGIN_VERIFY_SECRET_ARN",
                    props.x_origin_verify_secret.secret_arn,
                )
        else:
            # --- Backward-compatible path: create PythonLambdaConstruct ---
            # Lazy import to avoid circular dependency
            from .python_lambda import PythonLambdaConstruct, PythonLambdaProps

            # Build API-specific environment variables
            api_env_vars = {
                "RESOURCE_NAME": props.resource_path,
                **(props.environment_variables or {}),
            }

            # Add X-Origin-Verify secret ARN if provided
            if props.x_origin_verify_secret and props.enable_origin_verify:
                api_env_vars["X_ORIGIN_VERIFY_SECRET_ARN"] = props.x_origin_verify_secret.secret_arn

            self._lambda = PythonLambdaConstruct(
                self,
                "Function",
                props=PythonLambdaProps(
                    function_name=props.function_name,
                    entry=props.entry,
                    environment=props.environment,
                    metrics_namespace=props.metrics_namespace,
                    resource_prefix=props.resource_prefix,
                    description=props.description or f"API handler for /{props.resource_path}",
                    profile=props.profile or LambdaProfiles.API,
                    handler=props.handler or "handler.handler",
                    architecture=props.architecture,
                    additional_layers=props.additional_layers,
                    environment_variables=api_env_vars,
                    vpc_config=props.vpc_config,
                    log_retention=props.log_retention,
                    log_removal_policy=props.log_removal_policy,
                    reserved_concurrent_executions=props.reserved_concurrent_executions,
                    enable_tracing=props.enable_tracing,
                    # A nested path is not a valid service name ("models/runtime-api"),
                    # so a nested mount names its service after its function instead.
                    service_name=props.service_name
                    or (
                        props.function_name
                        if len(self._segments) > 1
                        else f"{props.resource_path}-api"
                    ),
                    log_level=props.log_level,
                    debug_mode=props.debug_mode,
                    execution_role=props.execution_role,
                    exclude=props.exclude,
                    snap_start=props.snap_start,
                    provisioned_concurrent_executions=props.provisioned_concurrent_executions,
                    # Forwarded explicitly because this block copies props field by
                    # field: a new base prop is silently dropped here unless added,
                    # and dropping this one means the API Lambdas — the most
                    # user-visible functions in the platform — get no alarms while
                    # every worker does.
                    alarm_topic=props.alarm_topic,
                ),
            )

        # Grant Secrets Manager read permission for X-Origin-Verify secret
        if props.x_origin_verify_secret and props.enable_origin_verify:
            props.x_origin_verify_secret.grant_read(self._lambda.function)

        # Create API Gateway integration if REST API provided
        if props.rest_api:
            self._setup_api_gateway_integration(props)

    def _setup_api_gateway_integration(self, props: ApiLambdaProps) -> None:
        """Set up API Gateway integration with proxy+ pattern.

        Supports two authorizer modes:
        1. authorizer_id (preferred): L1 authorizer ID from SSM. Uses CfnMethod
           overrides to set CUSTOM auth type. No L2 authorizer object needed.
           This is the cross-stack safe pattern — all service stacks reference
           the single authorizer created in ApiStack.
        2. authorizer (legacy): L2 IAuthorizer object. Works within a single
           stack but creates duplicate authorizer resources when used cross-stack.
        """
        api = props.rest_api
        if api is None:
            return

        # Create Lambda integration.
        #
        # Pin the integration (response) timeout explicitly instead of relying
        # on the undocumented AWS default. 29 s is the REST API hard maximum
        # without a Service Quotas increase; the API Lambda profile
        # (LambdaProfiles.API) is 35 s, so the function is intentionally a few
        # seconds longer-lived than the gateway. That ordering means a slow
        # request times out at the gateway (clean 504) instead of the Lambda
        # being killed mid-invocation.
        #
        # The target is ``invocable``: the ``live`` alias when provisioned
        # concurrency is configured, else the function. An unqualified function
        # ARN invokes ``$LATEST``, which has no pre-warmed capacity, so the
        # provisioned concurrency on the alias would be billed and never used.
        # CDK grants API Gateway invoke on whichever target this is.
        integration = apigw.LambdaIntegration(
            self._lambda.invocable,
            proxy=True,
            allow_test_invoke=True,
            timeout=Duration.seconds(ApiGateway.INTEGRATION_TIMEOUT_SECONDS),
        )

        # CORS options
        cors_options = apigw.CorsOptions(
            allow_origins=props.cors_config.allow_origins,
            allow_methods=props.cors_config.allow_methods,
            allow_headers=props.cors_config.allow_headers,
            allow_credentials=props.cors_config.allow_credentials,
            max_age=props.cors_config.max_age,
        )

        # Create root resource: /{resource_path} (or the leaf of a nested path)
        root_resource = self._resolve_parent(api, props, cors_options).add_resource(
            self._segments[-1],
            default_cors_preflight_options=cors_options,
        )

        # When using authorizer_id (L1), we add methods with no authorizer
        # and apply the authorizer via CfnMethod override afterwards.
        # When using authorizer (L2), we pass it directly to add_method.
        use_l1_authorizer = bool(props.authorizer_id)

        auth_type = None
        l2_authorizer = None
        if not use_l1_authorizer and props.authorizer:
            l2_authorizer = props.authorizer
            if isinstance(props.authorizer, apigw.TokenAuthorizer | apigw.RequestAuthorizer):
                auth_type = apigw.AuthorizationType.CUSTOM
            else:
                auth_type = apigw.AuthorizationType.COGNITO

        # Collect all created methods for post-creation authorization
        created_methods: list[apigw.Method] = []

        # Add methods to root resource (GET, POST, PUT, PATCH, DELETE by default)
        root_methods = (
            ("GET", "POST", "PUT", "PATCH", "DELETE")
            if props.root_methods is None
            else props.root_methods
        )
        for method in root_methods:
            m = root_resource.add_method(
                method,
                integration,
                api_key_required=props.api_key_required,
                authorizer=l2_authorizer,
                authorization_type=auth_type,
            )
            created_methods.append(m)

        # Create proxy resource: /{resource_path}/{proxy+}
        proxy_resource = root_resource.add_proxy(
            any_method=False,
            default_cors_preflight_options=cors_options,
        )

        # Add all methods to proxy resource
        for method in ["GET", "POST", "PUT", "PATCH", "DELETE"]:
            m = proxy_resource.add_method(
                method,
                integration,
                api_key_required=props.api_key_required,
                authorizer=l2_authorizer,
                authorization_type=auth_type,
            )
            created_methods.append(m)

        self._root_resource = root_resource
        self._proxy_resource = proxy_resource
        # Kept so add_resource_alias() can mount the SAME integration + auth on
        # another top-level path without re-deriving either.
        self._integration = integration
        self._cors_options = cors_options
        self._l2_authorizer = l2_authorizer
        self._auth_type = auth_type

        # Apply authorizer via L1 CfnMethod override.
        self._apply_authorization(created_methods)

    def _resolve_parent(
        self, api: apigw.IRestApi, props: ApiLambdaProps, cors_options: apigw.CorsOptions
    ) -> apigw.IResource:
        """The resource the leaf segment is added under.

        A single-segment path is added under the API root, exactly as before. For a
        nested path the leading segments come from ``parent_resource`` when given (its
        ``path`` must equal them), otherwise each one is reused when this app already
        declared it under the root and created when not.
        """
        leading = self._segments[:-1]
        if props.parent_resource is not None:
            expected = "/" + "/".join(leading)
            if props.parent_resource.path != expected:
                raise ValueError(
                    f"parent_resource path {props.parent_resource.path!r} does not match "
                    f"the leading segments {expected!r} of resource_path "
                    f"{props.resource_path!r}"
                )
            return props.parent_resource
        parent: apigw.IResource = api.root
        for segment in leading:
            parent = parent.get_resource(segment) or parent.add_resource(
                segment, default_cors_preflight_options=cors_options
            )
        return parent

    def _apply_authorization(self, created_methods: list[apigw.Method]) -> None:
        """Attach the configured authorizer to every method in ``created_methods``."""
        props = self._props
        use_l1_authorizer = bool(props.authorizer_id)
        l2_authorizer = self._l2_authorizer
        auth_type = self._auth_type
        if use_l1_authorizer:
            for m in created_methods:
                cfn_method = m.node.default_child
                if cfn_method is not None:
                    cfn_method.authorization_type = "CUSTOM"  # type: ignore[attr-defined]
                    cfn_method.authorizer_id = props.authorizer_id  # type: ignore[attr-defined]
        elif l2_authorizer and auth_type == apigw.AuthorizationType.CUSTOM:
            for m in created_methods:
                apply_custom_authorization(m, l2_authorizer)

    def add_resource_alias(self, path_part: str, methods: list[str]) -> apigw.Resource:
        """Mount this function on another top-level path: ``/{path_part}/{proxy+}``.

        For a service whose handler owns routes outside its own prefix. The tenants
        API serves ``POST /invitations/accept`` — deliberately top-level, since the
        caller is not yet a member of any tenant — but API Gateway only routed
        ``/tenants/*`` to it, so the route existed in code and was unreachable.

        Same integration and same authorizer as the primary resource, and only the
        listed ``methods``: the edge authorizer still decides every request, but
        a narrower method set means an unintended verb 404s at the gateway instead
        of reaching the handler.
        """
        if self._props.rest_api is None or not hasattr(self, "_integration"):
            raise ValueError("add_resource_alias requires the API integration to be set up")
        alias_root = self._props.rest_api.root.add_resource(
            path_part,
            default_cors_preflight_options=self._cors_options,
        )
        alias_proxy = alias_root.add_proxy(
            any_method=False,
            default_cors_preflight_options=self._cors_options,
        )
        created: list[apigw.Method] = []
        for method in methods:
            created.append(
                alias_proxy.add_method(
                    method,
                    self._integration,
                    api_key_required=self._props.api_key_required,
                    authorizer=self._l2_authorizer,
                    authorization_type=self._auth_type,
                )
            )
        self._apply_authorization(created)
        return alias_root

    def mount_routes(
        self, parent: apigw.IResource, routes: dict[str, tuple[str, ...]]
    ) -> list[apigw.Method]:
        """Serve explicit ``routes`` under another function's resource with this one.

        ``routes`` maps a path relative to ``parent`` (``""`` for ``parent`` itself,
        ``"account/change-password"``) to the methods to add there. API Gateway
        prefers an explicit resource over a sibling ``{proxy+}``, so the routes listed
        here reach this function while the rest of ``parent``'s subtree keeps going
        to its own. Same integration and authorizer as this function's own resource.
        """
        if not hasattr(self, "_integration"):
            raise ValueError("mount_routes requires the API integration to be set up")
        created: list[apigw.Method] = []
        for path, methods in routes.items():
            resource = parent
            for part in [p for p in path.split("/") if p]:
                existing = resource.get_resource(part)
                resource = existing or resource.add_resource(
                    part, default_cors_preflight_options=self._cors_options
                )
            for method in methods:
                created.append(
                    resource.add_method(
                        method,
                        self._integration,
                        api_key_required=self._props.api_key_required,
                        authorizer=self._l2_authorizer,
                        authorization_type=self._auth_type,
                    )
                )
        self._apply_authorization(created)
        return created

    @property
    def function(self) -> lambda_.Function:
        """Get the Lambda function."""
        return self._lambda.function

    @property
    def lambda_construct(self) -> BaseLambdaConstruct:
        """Get the underlying BaseLambdaConstruct."""
        return self._lambda

    @property
    def root_resource(self) -> apigw.Resource | None:
        """Get the root API Gateway resource."""
        return getattr(self, "_root_resource", None)

    @property
    def proxy_resource(self) -> apigw.ProxyResource | None:
        """Get the proxy API Gateway resource."""
        return getattr(self, "_proxy_resource", None)

    def grant_invoke(self, grantee) -> None:
        """Grant invoke permissions to a principal."""
        self._lambda.function.grant_invoke(grantee)


def _resource_segments(resource_path: str) -> list[str]:
    """Split ``resource_path`` into literal path parts, refusing empty or ``{…}`` parts.

    The proxy segment is always added by the construct, so a caller-supplied ``{…}``
    would mount a second greedy variable and is refused at synth.
    """
    segments = resource_path.strip("/").split("/")
    bad = [s for s in segments if not s or "{" in s or "}" in s]
    if bad:
        raise ValueError(
            f"resource_path {resource_path!r} must be literal segments separated by '/'"
        )
    return segments


@dataclass
class RestApiStackProps:
    """Properties for creating a REST API with multiple API Lambdas.

    Attributes:
        environment: Deployment environment
        api_name: Name of the REST API
        resources: Dict of resource_path -> entry mapping
        resource_prefix: Resource prefix from config (required — never hardcoded)
        authorizer: Optional shared authorizer
        x_origin_verify_secret: X-Origin-Verify secret for CloudFront validation (optional)
    """

    environment: str
    api_name: str
    resources: dict[str, str]  # {resource_path: entry_path}
    resource_prefix: str
    authorizer: apigw.IAuthorizer | None = None
    cors_config: CorsConfig = field(default_factory=CorsConfig)
    x_origin_verify_secret: secretsmanager.ISecret | None = None


def create_api_lambdas(
    scope: Construct,
    api: apigw.RestApi,
    props: RestApiStackProps,
) -> dict[str, ApiLambdaConstruct]:
    """Create multiple API Lambdas for a REST API.

    Helper function to create API Lambdas for multiple resources.

    Args:
        scope: CDK construct scope
        api: REST API to attach to
        props: Stack properties with resource mappings

    Returns:
        Dict of resource_path -> ApiLambdaConstruct

    Usage:
        ```python
        api = apigw.RestApi(self, "Api", ...)

        lambdas = create_api_lambdas(
            self,
            api,
            RestApiStackProps(
                environment="dev",
                api_name="media-lake",
                resources={
                    "assets": "backend/src/assets/api",
                    "collections": "backend/src/collections/api",
                    "users": "backend/src/users/api",
                },
                resource_prefix=resource_prefix,
                authorizer=cognito_authorizer,
                x_origin_verify_secret=x_origin_verify_secret,
            ),
        )

        # Access individual constructs
        assets_lambda = lambdas["assets"]
        ```
    """
    constructs = {}

    for resource_path, entry in props.resources.items():
        construct_id = f"{resource_path.title().replace('-', '')}Api"

        constructs[resource_path] = ApiLambdaConstruct(
            scope,
            construct_id,
            props=ApiLambdaProps(
                function_name=f"{resource_path}-api",
                entry=entry,
                environment=props.environment,
                metrics_namespace=getattr(props, "metrics_namespace", "MediaLake"),
                resource_prefix=props.resource_prefix,
                resource_path=resource_path,
                rest_api=api,
                authorizer=props.authorizer,
                cors_config=props.cors_config,
                x_origin_verify_secret=props.x_origin_verify_secret,
            ),
        )

    return constructs
