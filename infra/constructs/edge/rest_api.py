"""Base API Gateway construct for REST APIs with WAF, logging, and authentication.

Creates a centralized API Gateway REST API with:
- WAF Web ACL protection with AWS managed rules
- CloudWatch access logging with JSON format
- CORS configuration with gateway response headers
- Optional Cognito User Pools authorization
- X-Origin-Verify secret for CloudFront integration
- SSM parameters for cross-stack references

"""

import contextlib
import json
from dataclasses import dataclass, field

from aws_cdk import Duration, RemovalPolicy
from aws_cdk import aws_apigateway as apigateway
from aws_cdk import aws_cognito as cognito
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_iam as iam
from aws_cdk import aws_logs as logs
from aws_cdk import aws_secretsmanager as secretsmanager
from aws_cdk import aws_ssm as ssm
from aws_cdk import aws_wafv2 as wafv2

from constants import ApiGateway, CloudWatch, SSMPaths

from .._cdk import Construct
from . import waf_rules


@dataclass
class BaseApiGatewayProps:
    """Properties for BaseApiGateway construct.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        app_name: Application name from config (e.g., "medialake")
        user_pool: Cognito User Pool for authentication (optional, legacy)
        user_pool_id: Cognito User Pool ID for authentication (optional, preferred)
        deploy_api: Whether to deploy the API immediately (default: False)
        enable_waf: Whether to enable WAF protection (default: True)
        allowed_origins: List of allowed CORS origins
        endpoint_type: API endpoint type (EDGE or REGIONAL)
        throttling_rate_limit: Requests per second limit (optional, uses env defaults)
        throttling_burst_limit: Burst request limit (optional, uses env defaults)
    """

    environment: str
    resource_prefix: str
    app_name: str
    user_pool: cognito.IUserPool | None = None
    user_pool_id: str | None = None
    deploy_api: bool = False
    enable_waf: bool = True
    allowed_origins: list[str] = field(default_factory=lambda: ["http://localhost:5173"])
    endpoint_type: str = ApiGateway.EDGE
    #: The ``execute-api`` interface endpoint a PRIVATE API answers on. Required for
    #: PRIVATE, refused otherwise.
    vpc_endpoint_id: str | None = None
    throttling_rate_limit: int | None = None
    throttling_burst_limit: int | None = None
    log_retention: logs.RetentionDays | None = None


@dataclass
class ApiGatewayLookup:
    """Result of SSM lookup for API Gateway configuration.

    Attributes:
        rest_api_id: The REST API ID
        rest_api_endpoint: The REST API endpoint URL
        root_resource_id: The root resource ID (for cross-stack attachment)
        stage_arn: The stage ARN
        waf_acl_arn: The WAF Web ACL ARN (if WAF enabled)
    """

    rest_api_id: str
    rest_api_endpoint: str
    root_resource_id: str
    stage_arn: str
    waf_acl_arn: str | None = None


class BaseApiGateway(Construct):
    """Base API Gateway construct with WAF, logging, and authentication.

    This construct creates:
    - REST API with configurable endpoint type (EDGE or REGIONAL)
    - WAF Web ACL with AWS managed rules (optional)
    - Cognito User Pools Authorizer (if user_pool provided)
    - X-Origin-Verify secret for CloudFront integration
    - CloudWatch access logs with JSON format
    - SSM parameters for cross-stack references

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: BaseApiGatewayProps,
    ) -> None:
        super().__init__(scope, construct_id)

        # Validate props
        self._validate_props(props)

        self._environment = props.environment
        self._resource_prefix = props.resource_prefix
        self._app_name = props.app_name
        self._enable_waf = props.enable_waf
        self._deploy_api = props.deploy_api

        # Resolve log retention from config or use default
        self._log_retention = props.log_retention or CloudWatch.days_to_retention(
            CloudWatch.DEFAULT_RETENTION_DAYS
        )

        # Determine throttling limits based on environment
        rate_limit = props.throttling_rate_limit
        burst_limit = props.throttling_burst_limit
        if rate_limit is None:
            rate_limit = (
                ApiGateway.THROTTLING_RATE_LIMIT_PROD
                if props.environment == "prod"
                else ApiGateway.THROTTLING_RATE_LIMIT_DEV
            )
        if burst_limit is None:
            burst_limit = (
                ApiGateway.THROTTLING_BURST_LIMIT_PROD
                if props.environment == "prod"
                else ApiGateway.THROTTLING_BURST_LIMIT_DEV
            )

        # Create WAF resources (if enabled)
        self._waf_acl: wafv2.CfnWebACL | None = None
        self._waf_log_group: logs.LogGroup | None = None
        if props.enable_waf:
            self._create_waf_resources(props)

        # Create access log group
        self._access_log_group = self._create_access_log_group(props)

        # Create deployment options
        self._deploy_options = self._create_deploy_options(rate_limit, burst_limit, props)

        # Create REST API
        self._rest_api = self._create_rest_api(props)

        # The stage's execution log group, where data trace writes bodies.
        # API Gateway creates it on first write, so no LogGroup can own it;
        # LogRetention creates it if missing and sets the retention. DESTROY lets a stack delete remove it.
        self._execution_log_retention = logs.LogRetention(
            self,
            "ExecutionLogRetention",
            log_group_name=(
                f"API-Gateway-Execution-Logs_{self._rest_api.rest_api_id}/"
                f"{ApiGateway.DEFAULT_STAGE_NAME}"
            ),
            retention=CloudWatch.days_to_retention(ApiGateway.EXECUTION_LOG_RETENTION_DAYS),
            removal_policy=RemovalPolicy.DESTROY,
        )

        # Add gateway responses for CORS
        self._add_gateway_responses()

        # NOTE: We intentionally do NOT grant the apigateway.amazonaws.com service
        # principal write access to the access log group. API Gateway writes both
        # execution and access logs using the account-level CloudWatch Logs role
        # provisioned by ``cloud_watch_role=True`` on the RestApi (AWS::ApiGateway::Account),
        # not a resource-based policy on the log group. Adding a grant here would emit a
        # redundant AWS::Logs::ResourcePolicy, which counts against the hard limit of
        # 10 CloudWatch Logs resource policies per account per region.

        # Store user pool for lazy authorizer creation
        # Support both direct user_pool object and user_pool_id string
        self._user_pool = props.user_pool
        self._user_pool_id = props.user_pool_id
        self._authorizer: apigateway.CognitoUserPoolsAuthorizer | None = None

        # Create X-Origin-Verify secret
        self._x_origin_verify_secret = self._create_origin_verify_secret()

        # Associate WAF and create SSM parameters (if deploying)
        if props.deploy_api:
            if props.enable_waf and self._waf_acl:
                self._create_waf_association()
            self._create_ssm_parameters()

    def _validate_props(self, props: BaseApiGatewayProps) -> None:
        """Validate construct properties."""
        # Environment validation - must be non-empty alphanumeric with hyphens
        if not props.environment or not props.environment.strip():
            raise ValueError("environment must be a non-empty string")

        valid_endpoint_types = [ApiGateway.EDGE, ApiGateway.REGIONAL, ApiGateway.PRIVATE]
        if props.endpoint_type not in valid_endpoint_types:
            raise ValueError(
                f"endpoint_type must be {ApiGateway.EDGE}, {ApiGateway.REGIONAL} "
                f"or {ApiGateway.PRIVATE}"
            )
        if (props.endpoint_type == ApiGateway.PRIVATE) != bool(props.vpc_endpoint_id):
            raise ValueError(
                f"a {ApiGateway.PRIVATE} API needs vpc_endpoint_id, and only a "
                f"{ApiGateway.PRIVATE} API takes one"
            )

        if props.throttling_rate_limit is not None and props.throttling_rate_limit <= 0:
            raise ValueError("throttling_rate_limit must be positive")

        if props.throttling_burst_limit is not None and props.throttling_burst_limit <= 0:
            raise ValueError("throttling_burst_limit must be positive")

    def _create_waf_resources(self, props: BaseApiGatewayProps) -> None:
        """Create WAF Web ACL and logging configuration."""
        # Create WAF log group (must start with "aws-waf-logs-")
        self._waf_log_group = logs.LogGroup(
            self,
            "WafLogGroup",
            log_group_name=f"{ApiGateway.WAF_LOG_GROUP_PREFIX}{props.app_name}-{props.environment}-api-gateway",
            retention=self._log_retention,
            removal_policy=RemovalPolicy.DESTROY,
        )

        # Create WAF Web ACL with managed rules. The rule list comes from
        # waf_rules.py, the same builder the CloudFront ACL uses: API requests
        # traverse BOTH ACLs, so their overrides must be identical.
        self._waf_acl = wafv2.CfnWebACL(
            self,
            "WafAcl",
            default_action=wafv2.CfnWebACL.DefaultActionProperty(allow={}),
            scope="REGIONAL",
            visibility_config=waf_rules.web_acl_visibility(
                f"{props.app_name}-{props.environment}-api-gateway-waf"
            ),
            # "Metric" suffix preserves the metric names this ACL has always published.
            rules=waf_rules.managed_baseline_rules(metric_suffix="Metric"),
        )

        # Create WAF logging configuration
        wafv2.CfnLoggingConfiguration(
            self,
            "WafLoggingConfig",
            resource_arn=self._waf_acl.attr_arn,
            log_destination_configs=[self._waf_log_group.log_group_arn],
        )

    def _create_access_log_group(self, props: BaseApiGatewayProps) -> logs.LogGroup:
        """Create CloudWatch log group for API access logs."""
        return logs.LogGroup(
            self,
            "AccessLogGroup",
            log_group_name=f"{ApiGateway.access_log_group_name(props.resource_prefix)}-{props.environment}",
            retention=self._log_retention,
            removal_policy=RemovalPolicy.DESTROY,
        )

    def _create_deploy_options(
        self,
        rate_limit: int,
        burst_limit: int,
        props: BaseApiGatewayProps,  # noqa: ARG002
    ) -> apigateway.StageOptions:
        """Create stage deployment options."""
        # Custom access log format. Preserves the previous standard fields and ADDS
        # integration/latency/error fields that json_with_standard_fields cannot emit
        # but are essential for diagnosing 504s and slow backends:
        #   - responseLatency / integrationLatency: total vs. backend-only time (spot slow
        #     Lambdas and integration timeouts).
        #   - integrationStatus / integrationError / integrationErrorMessage: what the
        #     backend returned and why a 5xx/504 occurred.
        #   - error.message / error.responseType: e.g. "INTEGRATION_TIMEOUT".
        #   - authorizer.* : authorizer latency/error (separates auth cost from backend).
        #   - xrayTraceId: correlate the request with its X-Ray trace.
        # Empty context variables render as "-".
        access_log_format = apigateway.AccessLogFormat.custom(
            json.dumps(
                {
                    "requestId": "$context.requestId",
                    "extendedRequestId": "$context.extendedRequestId",
                    "ip": "$context.identity.sourceIp",
                    "caller": "$context.identity.caller",
                    "user": "$context.identity.user",
                    "principalId": "$context.authorizer.principalId",
                    "requestTime": "$context.requestTime",
                    "httpMethod": "$context.httpMethod",
                    "resourcePath": "$context.resourcePath",
                    "path": "$context.path",
                    "status": "$context.status",
                    "protocol": "$context.protocol",
                    "responseLength": "$context.responseLength",
                    "responseLatency": "$context.responseLatency",
                    "integrationLatency": "$context.integrationLatency",
                    "integrationStatus": "$context.integrationStatus",
                    "integrationError": "$context.integration.error",
                    "integrationErrorMessage": "$context.integrationErrorMessage",
                    "errorMessage": "$context.error.message",
                    "errorResponseType": "$context.error.responseType",
                    "authorizerError": "$context.authorizer.error",
                    "authorizerLatency": "$context.authorizer.latency",
                    "wafResponseCode": "$context.wafResponseCode",
                    "xrayTraceId": "$context.xrayTraceId",
                }
            )
        )

        # Per-path overrides. API Gateway applies a method setting INSTEAD of the stage
        # default for that path, so every stage value is restated and only data trace
        # differs — otherwise these routes would silently lose their INFO logging,
        # metrics and throttling along with body logging.
        credential_route_options = apigateway.MethodDeploymentOptions(
            data_trace_enabled=False,
            logging_level=apigateway.MethodLoggingLevel.INFO,
            metrics_enabled=True,
            throttling_rate_limit=rate_limit,
            throttling_burst_limit=burst_limit,
        )
        method_options = {
            f"{path}/{method}": credential_route_options
            for path in ApiGateway.NO_DATA_TRACE_RESOURCE_PATHS
            for method in ApiGateway.NO_DATA_TRACE_METHODS
        }
        for path, methods in ApiGateway.NO_DATA_TRACE_ROUTE_METHODS.items():
            for method in methods:
                method_options[f"{path}/{method}"] = credential_route_options
        # Public password reset: no body logging, and a throttle of its own.
        for path, (rate, burst) in ApiGateway.PASSWORD_RESET_ROUTE_THROTTLES.items():
            method_options[f"{path}/POST"] = apigateway.MethodDeploymentOptions(
                data_trace_enabled=False,
                logging_level=apigateway.MethodLoggingLevel.INFO,
                metrics_enabled=True,
                throttling_rate_limit=rate,
                throttling_burst_limit=burst,
            )

        return apigateway.StageOptions(
            stage_name=ApiGateway.DEFAULT_STAGE_NAME,  # Use "v1" for CloudFront routing
            tracing_enabled=True,
            metrics_enabled=True,
            throttling_rate_limit=rate_limit,
            throttling_burst_limit=burst_limit,
            data_trace_enabled=True,
            access_log_destination=apigateway.LogGroupLogDestination(self._access_log_group),
            access_log_format=access_log_format,
            logging_level=apigateway.MethodLoggingLevel.INFO,
            method_options=method_options,
        )

    def _create_rest_api(self, props: BaseApiGatewayProps) -> apigateway.RestApi:
        """Create the REST API."""
        endpoint: dict = self._endpoint_arguments(props)

        # Build REST API with explicit parameters instead of kwargs unpacking
        if props.deploy_api:
            return apigateway.RestApi(
                self,
                "RestApi",
                rest_api_name=f"{props.app_name}-{props.environment}-api",
                description=f"Media Lake API - {props.environment}",
                **endpoint,
                cloud_watch_role=True,
                # Binary media types for the entity-view map proxy
                # (/entities/maps/* streams ALS vector tiles, sprite PNGs and glyph
                # PBFs). Additive: JSON routes use application/json, which is not in
                # this list, so their handling is unchanged. `*/*` is deliberately
                # NOT used — it would force every response through base64.
                binary_media_types=[
                    "application/octet-stream",
                    "application/x-protobuf",
                    "application/vnd.mapbox-vector-tile",
                    "image/png",
                ],
                default_cors_preflight_options=apigateway.CorsOptions(
                    allow_origins=props.allowed_origins,
                    allow_methods=apigateway.Cors.ALL_METHODS,
                    allow_headers=ApiGateway.CORS_ALLOWED_HEADERS,
                    max_age=Duration.seconds(ApiGateway.DEFAULT_CORS_MAX_AGE_SECONDS),
                ),
                deploy=True,
                deploy_options=self._deploy_options,
            )
        else:
            return apigateway.RestApi(
                self,
                "RestApi",
                rest_api_name=f"{props.app_name}-{props.environment}-api",
                description=f"Media Lake API - {props.environment}",
                **endpoint,
                cloud_watch_role=True,
                default_cors_preflight_options=apigateway.CorsOptions(
                    allow_origins=props.allowed_origins,
                    allow_methods=apigateway.Cors.ALL_METHODS,
                    allow_headers=ApiGateway.CORS_ALLOWED_HEADERS,
                    max_age=Duration.seconds(ApiGateway.DEFAULT_CORS_MAX_AGE_SECONDS),
                ),
                deploy=False,
            )

    def _endpoint_arguments(self, props: BaseApiGatewayProps) -> dict:
        """The ``RestApi`` arguments that decide who can reach the API.

        Public (EDGE or REGIONAL): the endpoint type and nothing else, as before.

        PRIVATE: the API answers only through an ``execute-api`` interface endpoint,
        and its resource policy refuses a call that arrives through any other one.
        The principal is ``*`` because the methods are authorized by the custom
        authorizer, not by IAM; the ``aws:SourceVpce`` condition is what makes the
        API private. Associating the endpoint with the API also gives it a second name,
        ``<api-id>-<vpce-id>.execute-api.<region>.amazonaws.com``, that resolves to the
        endpoint from anywhere; Media Lake's own callers use the API's usual name (see
        ``constructs.core.private_access.alias_private_api_host``).
        """
        if props.endpoint_type != ApiGateway.PRIVATE:
            endpoint_type = (
                apigateway.EndpointType.EDGE
                if props.endpoint_type == ApiGateway.EDGE
                else apigateway.EndpointType.REGIONAL
            )
            # An allow-all policy, not "no policy": CloudFormation does not clear a
            # resource policy when the property is removed, so a switch turned back off
            # (found by deploying private_api -> off) left the deny-unless-VPCE
            # statement on a REGIONAL API and every caller got 403. Allowing every
            # caller is what an API without a policy does; the authorizer decides.
            return {
                "endpoint_types": [endpoint_type],
                "policy": iam.PolicyDocument(
                    statements=[
                        iam.PolicyStatement(
                            effect=iam.Effect.ALLOW,
                            principals=[iam.AnyPrincipal()],
                            actions=["execute-api:Invoke"],
                            resources=["execute-api:/*"],
                        )
                    ]
                ),
            }

        vpc_endpoint = ec2.InterfaceVpcEndpoint.from_interface_vpc_endpoint_attributes(
            self, "PrivateApiEndpoint", vpc_endpoint_id=props.vpc_endpoint_id, port=443
        )
        invoke = {
            "principals": [iam.AnyPrincipal()],
            "actions": ["execute-api:Invoke"],
            "resources": ["execute-api:/*"],
        }
        return {
            "endpoint_configuration": apigateway.EndpointConfiguration(
                types=[apigateway.EndpointType.PRIVATE], vpc_endpoints=[vpc_endpoint]
            ),
            "policy": iam.PolicyDocument(
                statements=[
                    iam.PolicyStatement(effect=iam.Effect.ALLOW, **invoke),
                    iam.PolicyStatement(
                        effect=iam.Effect.DENY,
                        conditions={"StringNotEquals": {"aws:SourceVpce": props.vpc_endpoint_id}},
                        **invoke,
                    ),
                ]
            ),
        }

    def _add_gateway_responses(self) -> None:
        """Add gateway responses with CORS headers for 4XX and 5XX errors."""
        # Default 4XX response
        self._rest_api.add_gateway_response(
            "Default4XX",
            type=apigateway.ResponseType.DEFAULT_4_XX,
            response_headers={
                "Access-Control-Allow-Origin": "'*'",
                "Access-Control-Allow-Headers": "'*'",
            },
        )

        # Default 5XX response
        self._rest_api.add_gateway_response(
            "Default5XX",
            type=apigateway.ResponseType.DEFAULT_5_XX,
            response_headers={
                "Access-Control-Allow-Origin": "'*'",
                "Access-Control-Allow-Headers": "'*'",
            },
        )

        # Unauthorized (401) - when authorizer raises exception or returns Deny
        self._rest_api.add_gateway_response(
            "Unauthorized",
            type=apigateway.ResponseType.UNAUTHORIZED,
            status_code="401",
            response_headers={
                "Access-Control-Allow-Origin": "'*'",
                "Access-Control-Allow-Headers": "'*'",
            },
            templates={
                "application/json": '{"success":false,"error":{"code":"UNAUTHORIZED","message":"Invalid or expired authentication token"}}'
            },
        )

        # Access Denied (403) - when authorizer returns explicit Deny policy
        #
        # The message deliberately names BOTH possibilities. The authorizer is
        # fail-closed: a resource id that does not exist in the caller's tenant
        # partition reads as not-found and DENIES (resource_attributes.py),
        # so a 403 here can mean "no permission" OR "no such resource" — and it
        # must stay uniform, because a distinct not-found answer would hand an
        # unauthorized caller an existence oracle. A bare "Access denied" sent
        # operators chasing phantom permission problems for assets that were
        # simply deleted or mistyped.
        self._rest_api.add_gateway_response(
            "AccessDenied",
            type=apigateway.ResponseType.ACCESS_DENIED,
            status_code="403",
            response_headers={
                "Access-Control-Allow-Origin": "'*'",
                "Access-Control-Allow-Headers": "'*'",
            },
            templates={
                "application/json": '{"success":false,"error":{"code":"FORBIDDEN","message":"You don\'t have access to this resource, or it doesn\'t exist"}}'
            },
        )

        # Authorizer Failure (503, retryable) - when the authorizer Lambda fails
        self._rest_api.add_gateway_response(
            "AuthorizerFailure",
            type=apigateway.ResponseType.AUTHORIZER_FAILURE,
            status_code="503",
            response_headers={
                "Access-Control-Allow-Origin": "'*'",
                "Access-Control-Allow-Headers": "'*'",
                # A dependency fault or a run-lookup miss on a gateway
                # delegated call is retryable; callers retry with the same key.
                "Retry-After": "'2'",
            },
            templates={
                "application/json": '{"success":false,"error":{"code":"SERVICE_UNAVAILABLE","message":"Authorization service error"}}'
            },
        )

        # Authorizer Configuration Error
        self._rest_api.add_gateway_response(
            "AuthorizerConfigurationError",
            type=apigateway.ResponseType.AUTHORIZER_CONFIGURATION_ERROR,
            status_code="503",
            response_headers={
                "Access-Control-Allow-Origin": "'*'",
                "Access-Control-Allow-Headers": "'*'",
                # A dependency fault or a run-lookup miss on a gateway
                # delegated call is retryable; callers retry with the same key.
                "Retry-After": "'2'",
            },
            templates={
                "application/json": '{"success":false,"error":{"code":"SERVICE_UNAVAILABLE","message":"Authorization configuration error"}}'
            },
        )

    def _create_origin_verify_secret(self) -> secretsmanager.Secret:
        """Create X-Origin-Verify secret for CloudFront integration."""
        return secretsmanager.Secret(
            self,
            "XOriginVerifySecret",
            removal_policy=RemovalPolicy.DESTROY,
            generate_secret_string=secretsmanager.SecretStringGenerator(
                exclude_punctuation=True,
                generate_string_key="headerValue",
                secret_string_template="{}",
            ),
        )

    def get_or_create_authorizer(self) -> apigateway.CognitoUserPoolsAuthorizer | None:
        """Get or create the Cognito authorizer.

        The authorizer is created lazily when first requested to avoid
        CDK validation errors when the authorizer isn't used.

        Supports both direct user_pool object and user_pool_id string.
        When user_pool_id is provided, the UserPool is imported at deploy time.

        Returns:
            CognitoUserPoolsAuthorizer if user_pool or user_pool_id was provided, None otherwise
        """
        if self._user_pool is None and self._user_pool_id is None:
            return None

        if self._authorizer is None:
            # Use provided user_pool or import from user_pool_id
            user_pool = self._user_pool
            if user_pool is None and self._user_pool_id:
                # Import user pool using the ID (supports deploy-time resolution)
                user_pool = cognito.UserPool.from_user_pool_id(
                    self,
                    "ImportedUserPool",
                    self._user_pool_id,
                )

            if user_pool:
                self._authorizer = apigateway.CognitoUserPoolsAuthorizer(
                    self,
                    "CognitoAuthorizer",
                    cognito_user_pools=[user_pool],
                )

        return self._authorizer

    def _create_waf_association(self) -> None:
        """Associate WAF Web ACL with the API stage."""
        if not self._waf_acl or not self._rest_api.deployment_stage:
            return

        waf_association = wafv2.CfnWebACLAssociation(
            self,
            "WafAssociation",
            resource_arn=self._rest_api.deployment_stage.stage_arn,
            web_acl_arn=self._waf_acl.attr_arn,
        )
        waf_association.node.add_dependency(self._rest_api.deployment_stage)

    def _create_ssm_parameters(self) -> None:
        """Create SSM parameters for cross-stack references."""
        ssm.StringParameter(
            self,
            "RestApiIdParameter",
            parameter_name=SSMPaths.api_gateway_rest_api_id(
                self._resource_prefix, self._environment
            ),
            string_value=self._rest_api.rest_api_id,
            description="REST API ID",
        )

        ssm.StringParameter(
            self,
            "RestApiEndpointParameter",
            parameter_name=SSMPaths.api_gateway_rest_api_endpoint(
                self._resource_prefix, self._environment
            ),
            string_value=self._rest_api.url,
            description="REST API endpoint URL",
        )

        # Root resource ID — required for cross-stack resource attachment
        ssm.StringParameter(
            self,
            "RootResourceIdParameter",
            parameter_name=SSMPaths.api_gateway_root_resource_id(
                self._resource_prefix, self._environment
            ),
            string_value=self._rest_api.rest_api_root_resource_id,
            description="REST API root resource ID for cross-stack attachment",
        )

        if self._rest_api.deployment_stage:
            ssm.StringParameter(
                self,
                "StageArnParameter",
                parameter_name=SSMPaths.api_gateway_stage_arn(
                    self._resource_prefix, self._environment
                ),
                string_value=self._rest_api.deployment_stage.stage_arn,
                description="API Gateway stage ARN",
            )

        if self._enable_waf and self._waf_acl:
            ssm.StringParameter(
                self,
                "WafAclArnParameter",
                parameter_name=SSMPaths.api_gateway_waf_acl_arn(
                    self._resource_prefix, self._environment
                ),
                string_value=self._waf_acl.attr_arn,
                description="WAF Web ACL ARN",
            )

        # Store X-Origin-Verify secret ARN for Lambda validation
        ssm.StringParameter(
            self,
            "XOriginVerifySecretArnParameter",
            parameter_name=SSMPaths.x_origin_verify_secret_arn(
                self._resource_prefix, self._environment
            ),
            string_value=self._x_origin_verify_secret.secret_arn,
            description="X-Origin-Verify secret ARN for CloudFront integration",
        )

    @staticmethod
    def from_ssm_lookup(
        scope: Construct,
        _construct_id: str,
        resource_prefix: str,
        environment: str,
    ) -> ApiGatewayLookup:
        """Look up API Gateway configuration from SSM parameters.

        Args:
            scope: CDK construct scope
            construct_id: Unique identifier (unused, for consistency)
            resource_prefix: Resource prefix (e.g., "ml2")
            environment: Deployment environment (dev, staging, prod)

        Returns:
            ApiGatewayLookup with all configuration values
        """
        rest_api_id = ssm.StringParameter.value_from_lookup(
            scope, SSMPaths.api_gateway_rest_api_id(resource_prefix, environment)
        )
        rest_api_endpoint = ssm.StringParameter.value_from_lookup(
            scope, SSMPaths.api_gateway_rest_api_endpoint(resource_prefix, environment)
        )
        root_resource_id = ssm.StringParameter.value_from_lookup(
            scope, SSMPaths.api_gateway_root_resource_id(resource_prefix, environment)
        )
        stage_arn = ssm.StringParameter.value_from_lookup(
            scope, SSMPaths.api_gateway_stage_arn(resource_prefix, environment)
        )

        # WAF ACL ARN may not exist if WAF was disabled
        waf_acl_arn: str | None = None
        with contextlib.suppress(Exception):
            waf_acl_arn = ssm.StringParameter.value_from_lookup(
                scope, SSMPaths.api_gateway_waf_acl_arn(resource_prefix, environment)
            )

        return ApiGatewayLookup(
            rest_api_id=rest_api_id,
            rest_api_endpoint=rest_api_endpoint,
            root_resource_id=root_resource_id,
            stage_arn=stage_arn,
            waf_acl_arn=waf_acl_arn,
        )

    @staticmethod
    def import_rest_api(
        scope: Construct,
        construct_id: str,
        resource_prefix: str,
        environment: str,
        *,
        deploy_time: bool = False,
    ) -> apigateway.IRestApi:
        """Import the shared REST API from SSM for cross-stack attachment.

        Service stacks use this to attach their resources to the shared API Gateway
        without a direct stack dependency.

        Args:
            scope: CDK construct scope
            construct_id: Unique identifier for the imported resource
            resource_prefix: Resource prefix (e.g., "ml2")
            environment: Deployment environment (dev, staging, prod)
            deploy_time: If True, use deploy-time resolution (value_for_string_parameter)
                instead of synth-time lookup (value_from_lookup). Use True for service
                stacks that deploy after the API stack to avoid fresh-deploy failures.

        Returns:
            IRestApi that can be used with ApiLambdaConstruct
        """
        if deploy_time:
            rest_api_id = ssm.StringParameter.value_for_string_parameter(
                scope, SSMPaths.api_gateway_rest_api_id(resource_prefix, environment)
            )
            root_resource_id = ssm.StringParameter.value_for_string_parameter(
                scope, SSMPaths.api_gateway_root_resource_id(resource_prefix, environment)
            )
        else:
            rest_api_id = ssm.StringParameter.value_from_lookup(
                scope, SSMPaths.api_gateway_rest_api_id(resource_prefix, environment)
            )
            root_resource_id = ssm.StringParameter.value_from_lookup(
                scope, SSMPaths.api_gateway_root_resource_id(resource_prefix, environment)
            )

        return apigateway.RestApi.from_rest_api_attributes(
            scope,
            construct_id,
            rest_api_id=rest_api_id,
            root_resource_id=root_resource_id,
        )

    def add_cors_options_to_resource(self, resource: apigateway.IResource) -> bool:
        """Add CORS OPTIONS method to a resource.

        Use this when adding resources after the API is created and
        default_cors_preflight_options doesn't apply.

        Args:
            resource: The API Gateway resource to add OPTIONS to

        Returns:
            True if OPTIONS was added, False if it already exists
        """
        try:
            resource.add_method(
                "OPTIONS",
                apigateway.MockIntegration(
                    integration_responses=[
                        {
                            "statusCode": "200",
                            "responseParameters": {
                                "method.response.header.Access-Control-Allow-Headers": f"'{','.join(ApiGateway.CORS_ALLOWED_HEADERS)}'",
                                "method.response.header.Access-Control-Allow-Origin": "'*'",
                                "method.response.header.Access-Control-Allow-Methods": "'OPTIONS,GET,PUT,POST,DELETE,PATCH,HEAD'",
                            },
                        }
                    ],
                    passthrough_behavior=apigateway.PassthroughBehavior.NEVER,
                    request_templates={"application/json": '{"statusCode": 200}'},
                ),
                method_responses=[
                    {
                        "statusCode": "200",
                        "responseParameters": {
                            "method.response.header.Access-Control-Allow-Headers": True,
                            "method.response.header.Access-Control-Allow-Methods": True,
                            "method.response.header.Access-Control-Allow-Origin": True,
                        },
                    }
                ],
                authorization_type=apigateway.AuthorizationType.NONE,
            )
            return True
        except Exception:
            # Method may already exist
            return False

    @property
    def rest_api(self) -> apigateway.RestApi:
        """Returns the REST API."""
        return self._rest_api

    @property
    def authorizer(self) -> apigateway.CognitoUserPoolsAuthorizer | None:
        """Returns the Cognito authorizer (None if not configured).

        Note: The authorizer is created lazily when first accessed to avoid
        CDK validation errors. Use get_or_create_authorizer() for explicit control.
        """
        return self._authorizer

    @property
    def user_pool(self) -> cognito.IUserPool | None:
        """Returns the configured user pool (None if not configured)."""
        return self._user_pool

    @property
    def x_origin_verify_secret(self) -> secretsmanager.Secret:
        """Returns the X-Origin-Verify secret."""
        return self._x_origin_verify_secret

    @property
    def deploy_options(self) -> apigateway.StageOptions:
        """Returns the stage deployment options for manual deployment."""
        return self._deploy_options

    @property
    def waf_acl(self) -> wafv2.CfnWebACL | None:
        """Returns the WAF Web ACL (None if WAF disabled)."""
        return self._waf_acl

    @property
    def root_resource(self) -> apigateway.IResource:
        """Returns the root resource for adding child resources."""
        return self._rest_api.root
