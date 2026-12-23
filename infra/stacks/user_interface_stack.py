"""User Interface stack for Media Lake - Automated S3, CloudFront, and CodeBuild deployment."""

import os
from dataclasses import dataclass
from pathlib import Path

from aws_cdk import CfnOutput, CustomResource, Duration, Fn, RemovalPolicy, Stack
from aws_cdk import aws_certificatemanager as acm
from aws_cdk import aws_cloudfront as cloudfront
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_route53 as route53
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_secretsmanager as secretsmanager
from aws_cdk import aws_ssm as ssm

from config.models.network_models import PrivateDeploymentConfig
from constants import S3, CloudFront, CloudWatch, Edge, LifecycleConfig, SSMPaths
from constants import Lambda as LambdaConstants
from constructs._cdk import Construct
from constructs.compute.custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)
from constructs.core.private_access import (
    api_host,
    endpoint_network_interface_ids,
    import_core_vpc,
)
from constructs.data.centralized_logs_bucket import (
    CentralizedLogsBucket,
    CentralizedLogsBucketProps,
)
from constructs.data.derived_bucket import DerivedBucket
from constructs.data.display_bucket import DisplayBucket
from constructs.edge.automated_ui_deployment import (
    AutomatedUIDeployment,
    AutomatedUIDeploymentProps,
    PrivateUiSettings,
)
from constructs.edge.cross_region_ssm import CrossRegionSsmValue
from constructs.edge.media_delivery import MediaDelivery, MediaDeliveryProps
from constructs.edge.media_gate import MediaGate, MediaGateProps
from constructs.edge.private_ui import PrivateApiRoute, PrivateRuntimeRoute


@dataclass
class UserInterfaceStackProps:
    """Properties for UserInterfaceStack.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix for naming (e.g., "ml2")
        friendly_name: Human-readable display name surfaced in the UI (default: "Media Lake")
        ui_debounce_ms: Debounce (ms) for UI inputs that drive a server fetch (default: 300)
        poster_frame_seconds: Seconds into a video of the still shown before it plays (default: 3)
        ui_source_path: Path to UI source directory (default: user_interface/)
        cognito_user_pool_id: Cognito User Pool ID
        cognito_user_pool_client_id: Cognito User Pool Client ID
        cognito_identity_pool_id: Cognito Identity Pool ID
        api_endpoint: API Gateway endpoint URL (legacy, for direct API access)
        api_gateway_endpoint: API Gateway endpoint URL for CloudFront routing
        websocket_endpoint: WebSocket API endpoint URL for real-time notifications
        x_origin_verify_secret_arn: X-Origin-Verify secret ARN for CloudFront integration
        custom_domain_name: Custom domain name (e.g., app.example.com)
        hosted_zone_id: Route 53 hosted zone ID for custom domain
        hosted_zone_name: Route 53 hosted zone name (e.g., example.com)
        certificate_arn: Existing ACM certificate ARN for the custom domain (us-east-1)
        web_acl_arn: Existing CLOUDFRONT-scope WAF Web ACL ARN (us-east-1)
        edge_web_acl_arn_parameter: SSM parameter (in edge_region) holding the ACL ARN
            EdgeStack created; used when web_acl_arn is not given
        edge_certificate_arn_parameter: SSM parameter (in edge_region) holding the
            certificate ARN EdgeStack issued; used when certificate_arn is not given
        edge_region: Region EdgeStack and its parameters live in (us-east-1)
        edge_fingerprint: EdgeStack's resource identity; re-triggers the cross-region
            read whenever an ARN the UI consumes can change
        price_class: CloudFront price class name (e.g. "PriceClass_100")
        static_ttls: (default, min, max) static-asset cache TTLs in seconds
        enable_access_logging: Enable S3 and CloudFront access logging
        removal_policy: Removal policy for resources
        logs_bucket: External centralized logs bucket (if not provided, looks up from SSM or creates one)
        use_existing_logs_bucket: If True, looks up logs bucket from SSM parameters (default: False)
        glacier_transition_months: Months until logs transition to Glacier (default: 6)
    """

    environment: str
    resource_prefix: str
    friendly_name: str = "Media Lake"
    ui_debounce_ms: int = 300
    poster_frame_seconds: int = 3
    max_review_subjects: int = 500
    entity_trash_retention_days: int = 30
    #: ``reframe.enabled``: whether the UI offers Reframe (aws-exports ``features.reframe``).
    reframe_enabled: bool = True
    ui_source_path: str | None = None
    cognito_user_pool_id: str | None = None
    cognito_user_pool_client_id: str | None = None
    cognito_identity_pool_id: str | None = None
    api_endpoint: str | None = None
    # API Gateway integration for CloudFront routing
    api_gateway_endpoint: str | None = None
    # WebSocket endpoint for real-time notifications
    websocket_endpoint: str | None = None
    x_origin_verify_secret_arn: str | None = None
    custom_domain_name: str | None = None
    hosted_zone_id: str | None = None
    hosted_zone_name: str | None = None
    certificate_arn: str | None = None
    web_acl_arn: str | None = None
    # CloudFront WAF (cdk-nag CFR2) + certificate from the us-east-1 EdgeStack.
    edge_web_acl_arn_parameter: str | None = None
    edge_certificate_arn_parameter: str | None = None
    #: Put MCP client access on this domain: /mcp to the AgentCore Gateway, /oauth/* and
    #: /.well-known/oauth-* to the OAuth front (McpAccessStack). Off with mcp_access.enabled=false.
    mcp_access_enabled: bool = True
    #: ``network.private_deployment``: serve the UI from S3 behind an internal load balancer
    #: instead of CloudFront. None keeps CloudFront.
    private_deployment: PrivateDeploymentConfig | None = None
    #: False with ``network.private_deployment``: no WebSocket API is deployed, so the web
    #: app is built with no WebSocket endpoint and polls instead.
    websocket_enabled: bool = True
    edge_region: str = Edge.REGION
    edge_fingerprint: str = ""
    price_class: str = CloudFront.DEFAULT_PRICE_CLASS
    static_ttls: tuple[int, int, int] = (
        CloudFront.DEFAULT_TTL,
        60,
        CloudFront.MAX_TTL,
    )
    # CloudFront geo restriction (per-env; cdk-nag CFR1).
    geo_restriction_locations: list[str] | None = None
    geo_restriction_type: str = "allowlist"
    enable_access_logging: bool = True
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    logs_bucket: s3.IBucket | None = None
    use_existing_logs_bucket: bool = False
    glacier_transition_months: int = LifecycleConfig.DEFAULT_GLACIER_MONTHS


class UserInterfaceStack(Stack):
    """Stack for deploying the Media Lake user interface.

    This stack creates all infrastructure needed for the UI and automatically
    builds and deploys the React application during `cdk deploy`:

    - S3 bucket for hosting static website assets
    - Centralized logs bucket (optional, can use existing via SSM lookup)
    - CloudFront distribution with security headers
    - CodeBuild project for building the UI
    - Custom resource that triggers build during deployment
    - Optional custom domain with Route 53 and ACM certificate

    The WAF WebACL and (optionally) the certificate come from the environment's
    us-east-1 EdgeStack; the custom domain is configured per environment under
    ``cloudfront.custom_domain`` in deploy-config.yaml.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: UserInterfaceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # Determine UI source path
        repo_root = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
        ui_source_path = props.ui_source_path or os.path.join(repo_root, "frontend")

        # Import hosted zone if provided
        hosted_zone = None
        if props.hosted_zone_id and props.hosted_zone_name:
            hosted_zone = route53.HostedZone.from_hosted_zone_attributes(
                self,
                "HostedZone",
                hosted_zone_id=props.hosted_zone_id,
                zone_name=props.hosted_zone_name,
            )

        # CloudFront only accepts us-east-1 certificates and CLOUDFRONT-scope WebACLs,
        # both of which EdgeStack owns. An explicit ARN wins; otherwise read the ARN
        # EdgeStack published (cross-region when this stack is not in us-east-1).
        # network.private_deployment has no distribution, so none of this applies to it.
        certificate_arn = (
            None
            if props.private_deployment
            else props.certificate_arn
            or self._edge_value("EdgeCertificateArn", props.edge_certificate_arn_parameter, props)
        )
        certificate = None
        if certificate_arn:
            certificate = acm.Certificate.from_certificate_arn(
                self,
                "Certificate",
                certificate_arn,
            )
        web_acl_arn = (
            None
            if props.private_deployment
            else props.web_acl_arn
            or self._edge_value("EdgeWebAclArn", props.edge_web_acl_arn_parameter, props)
        )
        private_site = self._private_site(props) if props.private_deployment else None

        # Resolve logs bucket: direct reference > SSM lookup > create new
        logs_bucket = props.logs_bucket
        self._logs_bucket = None

        if props.enable_access_logging and not logs_bucket:
            if props.use_existing_logs_bucket:
                # Look up existing logs bucket from SSM (no direct dependency)
                logs_bucket = CentralizedLogsBucket.from_ssm_lookup(
                    self,
                    "ImportedLogsBucket",
                    props.environment,
                    props.resource_prefix,
                )
            else:
                # Create a new logs bucket in this stack
                self._logs_bucket = CentralizedLogsBucket(
                    self,
                    "LogsBucket",
                    props=CentralizedLogsBucketProps(
                        environment=props.environment,
                        resource_prefix=props.resource_prefix,
                        removal_policy=props.removal_policy,
                        auto_delete_objects=props.removal_policy == RemovalPolicy.DESTROY,
                        infrequent_access_months=LifecycleConfig.DEFAULT_INFREQUENT_ACCESS_MONTHS,
                        glacier_months=props.glacier_transition_months,
                    ),
                )
                logs_bucket = self._logs_bucket.bucket

        # Resolve Cognito config: props > SSM lookup (deploy-time resolution)
        # Using value_for_string_parameter instead of value_from_lookup to allow
        # single-command deployment (cdk deploy --all) without requiring Auth stack
        # to be deployed first. The values resolve at CloudFormation deploy time.
        cognito_user_pool_id = (
            props.cognito_user_pool_id
            or ssm.StringParameter.value_for_string_parameter(
                self, SSMPaths.cognito_user_pool_id(props.resource_prefix, props.environment)
            )
        )
        cognito_user_pool_client_id = (
            props.cognito_user_pool_client_id
            or ssm.StringParameter.value_for_string_parameter(
                self, SSMPaths.cognito_user_pool_client_id(props.resource_prefix, props.environment)
            )
        )
        cognito_identity_pool_id = (
            props.cognito_identity_pool_id
            or ssm.StringParameter.value_for_string_parameter(
                self, SSMPaths.cognito_identity_pool_id(props.resource_prefix, props.environment)
            )
        )

        # Resolve API endpoint: props > SSM lookup (deploy-time resolution)
        # This allows single-command deployment with proper stack dependencies
        api_endpoint = props.api_endpoint or ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.api_gateway_rest_api_endpoint(props.resource_prefix, props.environment)
        )

        # Resolve API Gateway endpoint for CloudFront routing
        api_gateway_endpoint = (
            props.api_gateway_endpoint
            or ssm.StringParameter.value_for_string_parameter(
                self,
                SSMPaths.api_gateway_rest_api_endpoint(props.resource_prefix, props.environment),
            )
        )

        # Resolve X-Origin-Verify secret for CloudFront integration
        x_origin_verify_secret: secretsmanager.ISecret | None = None
        if props.x_origin_verify_secret_arn:
            x_origin_verify_secret = secretsmanager.Secret.from_secret_complete_arn(
                self, "XOriginVerifySecret", props.x_origin_verify_secret_arn
            )
        else:
            # Look up from SSM (deploy-time resolution)
            x_origin_verify_secret_arn = ssm.StringParameter.value_for_string_parameter(
                self, SSMPaths.x_origin_verify_secret_arn(props.resource_prefix, props.environment)
            )
            x_origin_verify_secret = secretsmanager.Secret.from_secret_complete_arn(
                self, "XOriginVerifySecret", x_origin_verify_secret_arn
            )

        # Resolve WebSocket endpoint for real-time notifications
        from constants import Notifications

        # None with network.private_deployment: there is no WebSocket API (and no SSM
        # parameter to read); the build then sets no VITE_WS_ENDPOINT and the app polls.
        websocket_endpoint: str | None = None
        if props.websocket_enabled:
            websocket_endpoint = (
                props.websocket_endpoint
                or ssm.StringParameter.value_for_string_parameter(
                    self,
                    Notifications.SSMPaths.websocket_endpoint(
                        props.resource_prefix, props.environment
                    ),
                )
            )

        # Managed media delivery plane (/media/* signed behaviors over the Derived
        # and Display buckets). The signing keypair is auto-provisioned at deploy
        # by a custom resource inside MediaDelivery — no out-of-band key file
        # required.
        derived_bucket = DerivedBucket.from_ssm_lookup(
            self, "DerivedBucketRef", props.environment, props.resource_prefix
        )
        display_bucket = DisplayBucket.from_ssm_lookup(
            self, "DisplayBucketRef", props.environment, props.resource_prefix
        )
        self._media_delivery = MediaDelivery(
            self,
            "MediaDelivery",
            props=MediaDeliveryProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                derived_bucket=derived_bucket,
                display_bucket=display_bucket,
                removal_policy=props.removal_policy,
            ),
        )
        # The signing key pair above is kept in the private UI too: the media service
        # signs its cookies with it, and the media gate checks them with its public key.
        # The CloudFront behaviors are not: there is no distribution, and the load
        # balancer's /media/* rule sends those requests to the gate instead.
        media_behaviors = {} if private_site else self._media_delivery.media_behaviors

        # MCP client access on this domain. The Gateway URL and the OAuth
        # front's API hostname come from SSM (AgentsServiceStack, McpAccessStack).
        if props.mcp_access_enabled:
            from constructs.edge.mcp_access import McpAccessBehaviors, McpAccessBehaviorsProps
            from stacks.mcp_access_stack import McpAccessStack

            if x_origin_verify_secret is None:
                raise ValueError("mcp_access requires the API's X-Origin-Verify secret")
            mcp_access = McpAccessBehaviors(
                self,
                "McpAccess",
                props=McpAccessBehaviorsProps(
                    environment=props.environment,
                    resource_prefix=props.resource_prefix,
                    # The external gateway: user-held MCP
                    # clients never reach the runtime's gateway.
                    gateway_mcp_url=ssm.StringParameter.value_for_string_parameter(
                        self,
                        SSMPaths.agents_external_gateway_url(
                            props.resource_prefix, props.environment
                        ),
                    ),
                    front_api_domain=ssm.StringParameter.value_for_string_parameter(
                        self,
                        SSMPaths.mcp_front_api_domain(props.resource_prefix, props.environment),
                    ),
                    front_api_stage=McpAccessStack.STAGE,
                    x_origin_verify_secret=x_origin_verify_secret,
                ),
            )
            media_behaviors = {**media_behaviors, **mcp_access.behaviors}

        # Create the automated UI deployment
        self._ui_deployment = AutomatedUIDeployment(
            self,
            "UIDeployment",
            props=AutomatedUIDeploymentProps(
                additional_behaviors=media_behaviors,
                private_site=private_site,
                ui_source_path=ui_source_path,
                # The Claude plugin is only useful with the MCP endpoint on this domain.
                claude_plugin_source_path=(
                    os.path.join(repo_root, "extensions", "claude-plugin")
                    if props.mcp_access_enabled
                    else None
                ),
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                friendly_name=props.friendly_name,
                ui_debounce_ms=props.ui_debounce_ms,
                poster_frame_seconds=props.poster_frame_seconds,
                max_review_subjects=props.max_review_subjects,
                entity_trash_retention_days=props.entity_trash_retention_days,
                reframe_enabled=props.reframe_enabled,
                cognito_user_pool_id=cognito_user_pool_id,
                cognito_user_pool_client_id=cognito_user_pool_client_id,
                cognito_identity_pool_id=cognito_identity_pool_id,
                api_endpoint=api_endpoint,
                # API Gateway integration for CloudFront routing
                api_gateway_endpoint=api_gateway_endpoint,
                # WebSocket endpoint for real-time notifications
                websocket_endpoint=websocket_endpoint,
                x_origin_verify_secret=x_origin_verify_secret,
                custom_domain_name=props.custom_domain_name,
                hosted_zone=hosted_zone,
                certificate=certificate,
                web_acl_arn=web_acl_arn,
                price_class=getattr(
                    cloudfront.PriceClass, CloudFront.price_class_member(props.price_class)
                ),
                static_ttls=props.static_ttls,
                geo_restriction_locations=props.geo_restriction_locations,
                geo_restriction_type=props.geo_restriction_type,
                removal_policy=props.removal_policy,
                enable_access_logging=props.enable_access_logging,
                logs_bucket=logs_bucket,
                cloudfront_log_prefix=S3.LogPrefixes.CLOUDFRONT,
                s3_access_log_prefix=f"{S3.LogPrefixes.S3_ACCESS}ui/",
            ),
        )

        self._lock_intake_bucket_cors(props)
        if props.mcp_access_enabled:
            self._register_mcp_callbacks(props)

        self._create_agents_oauth_identity(props)

        # Additional outputs
        CfnOutput(
            self,
            "DeploymentInstructions",
            value=f"UI deployed at: {self._ui_deployment.url}",
            description="Deployment complete - UI is accessible at this URL",
        )

    def _private_site(self, props: UserInterfaceStackProps) -> PrivateUiSettings:
        """The network side of the private front, read from what CoreStack published.

        The load balancer can only target addresses in the VPC: the S3 interface
        endpoint for the UI's files, and the execute-api endpoint for ``/v1/*`` (the
        REST API is private in the same deployment).
        """
        private = props.private_deployment
        # Config validation guarantees these when private_deployment is enabled
        # (PrivateDeploymentConfig._complete_when_enabled); asserted for the type checker.
        if private is None or not private.domain_name or not private.certificate_arn:
            raise ValueError("network.private_deployment needs domain_name and certificate_arn")
        domain_name: str = private.domain_name
        prefix, env = props.resource_prefix, props.environment
        rest_api_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.api_gateway_rest_api_id(prefix, env)
        )
        api_route = PrivateApiRoute(
            network_interface_ids=endpoint_network_interface_ids(
                self,
                SSMPaths.private_api_vpc_endpoint_eni_ids(prefix, env),
                resource_prefix=prefix,
                environment=env,
            ),
            host=api_host(rest_api_id),
        )
        return PrivateUiSettings(
            vpc=import_core_vpc(self, "PrivateUiVpc", resource_prefix=prefix, environment=env),
            domain_name=domain_name,
            certificate_arn=private.certificate_arn,
            allowed_cidrs=list(private.allowed_cidrs),
            s3_endpoint_id=ssm.StringParameter.value_for_string_parameter(
                self, SSMPaths.private_ui_s3_endpoint_id(prefix, env)
            ),
            s3_network_interface_ids=endpoint_network_interface_ids(
                self,
                SSMPaths.private_ui_s3_endpoint_eni_ids(prefix, env),
                resource_prefix=prefix,
                environment=env,
            ),
            hosted_zone_id=private.hosted_zone_id,
            hosted_zone_name=private.hosted_zone_name,
            api_route=api_route,
            # /runtimes/*: the AI assistant's stream, through the bedrock-agentcore
            # endpoint (the agents API names this site as the stream origin).
            runtime_route=PrivateRuntimeRoute(
                network_interface_ids=endpoint_network_interface_ids(
                    self,
                    SSMPaths.private_ui_agentcore_endpoint_eni_ids(prefix, env),
                    resource_prefix=prefix,
                    environment=env,
                ),
                host=f"bedrock-agentcore.{self.region}.amazonaws.com",
            ),
            # /media/* behind the load balancer: the signed-cookie check CloudFront does
            # in public mode, against the same Derived and Display buckets.
            media_gate=MediaGate(
                self,
                "MediaGate",
                props=MediaGateProps(
                    environment=env,
                    resource_prefix=prefix,
                    site_domain=domain_name,
                    derived_bucket=DerivedBucket.from_ssm_lookup(
                        self, "MediaGateDerivedBucket", env, prefix
                    ),
                    display_bucket=DisplayBucket.from_ssm_lookup(
                        self, "MediaGateDisplayBucket", env, prefix
                    ),
                ),
            ).function,
        )

    def _lock_intake_bucket_cors(self, props: UserInterfaceStackProps) -> None:
        """Write the intake bucket's browser-upload CORS rule for THIS app's origins.

        storage-and-media-delivery: "CORS locked to known app origins (no
        ``*``)". The bucket is created in DataPlaneStack before the distribution
        exists, so its construct cannot name the origin; the rule is written here,
        once both exist, and nothing else declares CORS on that bucket (two writers
        would fight on every deploy). Origins: the distribution's default domain
        and the custom domain when one is configured.
        """
        handler_path = Path(__file__).parent.parent / "custom_resources" / "intake_bucket_cors"
        function_name = f"{props.resource_prefix}-{props.environment}-intake-bucket-cors"
        bucket_name = ssm.StringParameter.value_for_string_parameter(
            self, f"/{props.resource_prefix}/{props.environment}/uploads/bucket-name"
        )
        origins = [f"https://{self._ui_deployment.distribution.distribution_domain_name}"]
        if props.custom_domain_name:
            origins.append(f"https://{props.custom_domain_name}")

        log_group = logs.LogGroup(
            self,
            "IntakeBucketCorsLogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS),
            removal_policy=RemovalPolicy.DESTROY,
        )
        fn = lambda_.Function(
            self,
            "IntakeBucketCorsFn",
            function_name=function_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="handler.handler",
            code=lambda_.Code.from_asset(str(handler_path)),
            timeout=Duration.minutes(1),
            memory_size=LambdaConstants.Memory.API_LIGHT,
            description="Locks the intake bucket's browser-upload CORS to the app origins",
            log_group=log_group,
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:PutBucketCORS", "s3:GetBucketCORS", "s3:DeleteBucketCORS"],
                resources=[f"arn:aws:s3:::{bucket_name}"],
            )
        )
        provider = CustomResourceProvider(
            self,
            "IntakeBucketCorsProvider",
            props=CustomResourceProviderProps(handler=fn, removal_policy=RemovalPolicy.DESTROY),
        )
        CustomResource(
            self,
            "IntakeBucketCors",
            service_token=provider.service_token,
            properties={
                "BucketName": bucket_name,
                # A property change is what re-runs the resource; the origins ARE
                # the property, so a new domain re-writes the rule.
                "AllowedOrigins": origins,
            },
        )

    def _register_mcp_callbacks(self, props: UserInterfaceStackProps) -> None:
        """Add ``https://<app domain>/oauth/callback`` to the MCP client families' Cognito clients.

        The clients are created in McpAccessStack before this distribution exists, so their
        creation-time callback is the front's own API URL. The front binds a sign-in to the
        browser with a ``__Host-`` cookie on THIS domain, which a callback on the API host
        cannot see, so the public callback is registered here once the domain is known.
        Same pattern as ``_lock_intake_bucket_cors``.
        """
        from constants import SSMPaths as _SSMPaths

        handler_path = Path(__file__).parent.parent / "custom_resources" / "mcp_client_callbacks"
        function_name = f"{props.resource_prefix}-{props.environment}-mcp-client-callbacks"
        user_pool_id = ssm.StringParameter.value_for_string_parameter(
            self, _SSMPaths.cognito_user_pool_id(props.resource_prefix, props.environment)
        )
        client_ids_csv = ssm.StringParameter.value_for_string_parameter(
            self, _SSMPaths.mcp_client_ids_csv(props.resource_prefix, props.environment)
        )
        urls = [
            f"https://{self._ui_deployment.distribution.distribution_domain_name}/oauth/callback"
        ]
        if props.custom_domain_name:
            urls.append(f"https://{props.custom_domain_name}/oauth/callback")

        log_group = logs.LogGroup(
            self,
            "McpClientCallbacksLogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS),
            removal_policy=RemovalPolicy.DESTROY,
        )
        fn = lambda_.Function(
            self,
            "McpClientCallbacksFn",
            function_name=function_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="handler.handler",
            code=lambda_.Code.from_asset(str(handler_path)),
            timeout=Duration.minutes(1),
            memory_size=LambdaConstants.Memory.API_LIGHT,
            description="Registers the app's /oauth/callback on the MCP client families' Cognito clients",
            log_group=log_group,
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["cognito-idp:DescribeUserPoolClient", "cognito-idp:UpdateUserPoolClient"],
                resources=[
                    f"arn:aws:cognito-idp:{self.region}:{self.account}:userpool/{user_pool_id}"
                ],
            )
        )
        provider = CustomResourceProvider(
            self,
            "McpClientCallbacksProvider",
            props=CustomResourceProviderProps(handler=fn, removal_policy=RemovalPolicy.DESTROY),
        )
        CustomResource(
            self,
            "McpClientCallbacks",
            service_token=provider.service_token,
            properties={
                "UserPoolId": user_pool_id,
                "ClientIds": Fn.split(",", client_ids_csv),
                # A property change re-runs the resource: a new domain adds its callback and
                # the old one is removed (OldResourceProperties).
                "CallbackUrls": urls,
            },
        )

    def _edge_value(
        self, construct_id: str, parameter_name: str | None, props: UserInterfaceStackProps
    ) -> str | None:
        if not parameter_name:
            return None
        return CrossRegionSsmValue(
            self,
            construct_id,
            parameter_name=parameter_name,
            region=props.edge_region,
            fingerprint=props.edge_fingerprint,
        ).value

    def _create_agents_oauth_identity(self, props) -> None:
        """The agents workload identity whose session binding starts
        a user's consent. Its only return URL is the UI's landing route, which
        this stack owns; the URL goes to SSM for the agents API to read."""
        from aws_cdk import aws_bedrockagentcore as agentcore

        prefix, env = props.resource_prefix, props.environment
        return_url = f"{self._ui_deployment.url}/oauth/callback"
        agentcore.CfnWorkloadIdentity(
            self,
            "AgentsOAuthWorkloadIdentity",
            name=f"{prefix}-{env}-agents-oauth",
            allowed_resource_oauth2_return_urls=[return_url],
        )
        ssm.StringParameter(
            self,
            "AgentsOAuthReturnUrlParam",
            parameter_name=SSMPaths.agents_oauth_return_url(prefix, env),
            string_value=return_url,
            description="The OAuth landing route the agents workload identity returns to",
        )

    @property
    def ui_deployment(self) -> AutomatedUIDeployment:
        """Returns the AutomatedUIDeployment construct."""
        return self._ui_deployment

    @property
    def url(self) -> str:
        """Returns the UI URL."""
        return self._ui_deployment.url

    @property
    def distribution(self):
        """Returns the CloudFront distribution."""
        return self._ui_deployment.distribution

    @property
    def ui_bucket(self):
        """Returns the UI hosting bucket."""
        return self._ui_deployment.ui_bucket

    @property
    def logs_bucket(self) -> CentralizedLogsBucket | None:
        """Returns the centralized logs bucket construct, if created by this stack."""
        return self._logs_bucket
