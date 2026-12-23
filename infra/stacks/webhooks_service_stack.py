"""CDK stack for the Webhooks Service.

Deploys:

* **Hooks API** — a dedicated REGIONAL REST API with no authorizer, serving only
  ``POST /hooks/{endpointId}``. Authentication is each endpoint's own auth policy,
  evaluated by the ingress Lambda. Its own stage throttle and REGIONAL WAF (AWS managed
  baseline, IP reputation, per-IP rate limit), so a webhook storm cannot spend the main
  API's quota. Optional custom domain (``hooks.<domain>``) with a regional certificate.
* **Webhooks table** — endpoints (route + tenant record, GSI1 by pipeline), deliveries
  and refusals (GSI2 by time), settings, rate counters; TTL on ``ttl``.
* **Body key and prefix** — the claim-check for raw request bodies lives under
  ``webhooks/{tenant}/{endpoint}/...`` in the shared runtime-data bucket (DataPlaneStack,
  which expires the prefix after ``delivery_retention_days``). The stack owns the dedicated
  KMS key; every put names it, so the bucket's platform key never touches a body. The
  ingress Lambda may put and encrypt, never read; the management API may read and decrypt.
* **Ingress Lambda**, **management API Lambda** (``/webhooks`` on the shared authorized
  API) and **events worker** (pipeline lifecycle + run status, EventBridge → SQS).

Cross-stack references are SSM lookups, as everywhere else.
"""

from __future__ import annotations

from dataclasses import dataclass

import aws_cdk as cdk
from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_apigateway as apigateway
from aws_cdk import aws_certificatemanager as acm
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_logs as logs
from aws_cdk import aws_route53 as route53
from aws_cdk import aws_route53_targets as route53_targets
from aws_cdk import aws_ssm as ssm
from aws_cdk import aws_wafv2 as wafv2

from config.models.yaml_models import CloudFrontCustomDomainConfig, WebhooksConfig
from constants import SSMPaths, WebhooksService
from constructs._cdk import Construct
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.compute.lambda_profiles import LambdaProfiles
from constructs.compute.python_lambda import PythonLambdaConstruct
from constructs.core import ManagedQueue, ManagedQueueProps, import_observability
from constructs.data.app_bus import AppBusTarget, app_bus_rule
from constructs.data.tables import DynamoDBTable, DynamoDBTableProps, GSIConfig
from constructs.edge import waf_rules
from constructs.edge.rest_api import BaseApiGateway

_EXCLUDE = ["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"]


@dataclass
class ResolvedHooksDomain:
    domain_name: str
    certificate_arn: str | None
    hosted_zone_id: str | None
    hosted_zone_name: str | None


def resolve_hooks_domain(
    webhooks: WebhooksConfig, app_domain: CloudFrontCustomDomainConfig | None
) -> ResolvedHooksDomain | None:
    """The hooks hostname: explicit, else ``hooks.<app domain>`` when it can be certified.

    Deriving needs the app domain's hosted zone (to issue a regional DNS-validated
    certificate and the alias record); the app's own certificate is us-east-1 and cannot
    serve a regional API, so an app domain with only a certificate does not derive.
    """
    if webhooks.custom_domain is not None:
        d = webhooks.custom_domain
        return ResolvedHooksDomain(
            d.domain_name, d.certificate_arn, d.hosted_zone_id, d.hosted_zone_name
        )
    if webhooks.derive_domain_from_app and app_domain and app_domain.hosted_zone_id:
        return ResolvedHooksDomain(
            f"hooks.{app_domain.domain_name}",
            None,
            app_domain.hosted_zone_id,
            app_domain.hosted_zone_name,
        )
    return None


@dataclass
class WebhooksServiceStackProps:
    environment: str
    resource_prefix: str
    event_bus_name: str
    webhooks: WebhooksConfig
    app_domain: CloudFrontCustomDomainConfig | None = None
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class WebhooksServiceStack(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: WebhooksServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self._props = props
        prefix, env = props.resource_prefix, props.environment
        cfg = props.webhooks

        layer = PythonLambdaConstruct.lookup_domain_layer(
            self, domain_name="webhooks", resource_prefix=prefix, environment=env
        )
        factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=env, resource_prefix=prefix, event_bus_name=props.event_bus_name
            ),
        )
        observability = import_observability(self, resource_prefix=prefix, environment=env)

        self._table = self._create_table()
        self._body_key = self._create_body_key()
        # Imported by SSM name, as the other stacks do, so this stack deploys on its own.
        self._bucket_name = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.runtime_data_bucket_name(prefix, env)
        )
        self._bucket_arn = f"arn:aws:s3:::{self._bucket_name}"
        hooks_domain = resolve_hooks_domain(cfg, props.app_domain)

        # Named explicitly: connector key secrets admit this role by ARN string
        # (design: live-source-tams-webhooks step 3).
        self._ingress_role = iam.Role(
            self,
            "IngressRole",
            role_name=WebhooksService.ingress_role_name(prefix, env),
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            description="Webhooks ingress (hooks API) execution role",
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaBasicExecutionRole"
                ),
            ],
        )
        self._ingress = factory.custom_function(
            "IngressFn",
            entry="backend/src/webhooks/ingress",
            handler="handler.handler",
            function_name="webhooks-ingress",
            profile=LambdaProfiles.API,
            memory_size_mb=512,
            # TwelveLabs gives a delivery 5 s; answer well inside it.
            timeout=Duration.seconds(10),
            description="Webhooks ingress — verifies inbound requests and publishes WebhookReceived",
            domain_layer=layer,
            exclude=_EXCLUDE,
            environment_variables=self._common_env(),
            execution_role=self._ingress_role,
        )
        self._grant_ingress(self._ingress)

        self._hooks_api = self._create_hooks_api()
        base_url = self._create_custom_domain(hooks_domain) if hooks_domain else None
        if base_url is None:
            # The execute-api URL already includes the stage (``…/v1/``).
            base_url = cdk.Fn.join(
                "",
                [
                    "https://",
                    self._hooks_api.rest_api_id,
                    ".execute-api.",
                    self.region,
                    ".",
                    self.url_suffix,
                    "/",
                    self._hooks_api.deployment_stage.stage_name,
                ],
            )
        self._base_url = base_url
        if cfg.waf_enabled:
            self._create_waf()

        ssm.StringParameter(
            self,
            "BaseUrlParam",
            parameter_name=WebhooksService.SSMPaths.base_url(prefix, env),
            string_value=base_url,
            description="Public base URL of the inbound webhooks API",
        )

        self._api = self._create_management_api(factory, layer)
        self._worker = self._create_events_worker(factory, layer, observability)

        from constructs.edge.api_deployment import ApiDeploymentTrigger

        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=prefix,
            environment=env,
            stack_label="WebhooksServiceStack",
            depends_on=[self._api],
        )

        cdk.CfnOutput(self, "HooksBaseUrl", value=base_url)

    # ------------------------------------------------------------------ resources

    def _create_table(self) -> DynamoDBTable:
        p = self._props
        return DynamoDBTable(
            self,
            "WebhooksTable",
            props=DynamoDBTableProps(
                table_name=WebhooksService.TABLE,
                environment=p.environment,
                resource_prefix=p.resource_prefix,
                global_secondary_indexes=[
                    GSIConfig(
                        index_name="GSI1", partition_key_name="GSI1PK", sort_key_name="GSI1SK"
                    ),
                    GSIConfig(
                        index_name="GSI2", partition_key_name="GSI2PK", sort_key_name="GSI2SK"
                    ),
                ],
                time_to_live_attribute="ttl",
                point_in_time_recovery=True,
                removal_policy=p.removal_policy,
                ssm_path_prefix=f"/{p.resource_prefix}/{p.environment}/webhooks",
            ),
        )

    def _create_body_key(self) -> kms.Key:
        p = self._props
        return kms.Key(
            self,
            "BodyKey",
            enable_key_rotation=True,
            description="Webhook request bodies (claim-check)",
            removal_policy=p.removal_policy,
        )

    def _common_env(self) -> dict[str, str]:
        p = self._props
        return {
            "WEBHOOKS_TABLE": self._table.table.table_name,
            "WEBHOOKS_BODY_BUCKET": self._bucket_name,
            # Named on every put: the bucket default is the platform key, which the
            # ingress role cannot use.
            "WEBHOOKS_BODY_KMS_KEY_ARN": self._body_key.key_arn,
            "WEBHOOKS_PLATFORM": p.webhooks.platform_limits_json(),
            "RESOURCE_PREFIX": p.resource_prefix,
            "ENVIRONMENT": p.environment,
            "POWERTOOLS_METRICS_NAMESPACE": "MediaLake/Webhooks",
        }

    def _secret_arn_pattern(self) -> str:
        p = self._props
        return (
            f"arn:aws:secretsmanager:{self.region}:{self.account}:secret:"
            f"{p.resource_prefix}-{p.environment}/*/{WebhooksService.SECRETS_PATH_SEGMENT}/*"
        )

    def _connector_key_arn_pattern(self) -> str:
        """Every connector's webhook key secret (``…/connector/{id}/webhook-key-XXXXXX``)."""
        p = self._props
        return (
            f"arn:aws:secretsmanager:{self.region}:{self.account}:secret:"
            f"{p.resource_prefix}-{p.environment}/*/connector/*/webhook-key-*"
        )

    def _integration_secret_arn_pattern(self) -> str:
        """Every Integration's secret (``…/{tenant}/integration/{id}-XXXXXX``)."""
        p = self._props
        return (
            f"arn:aws:secretsmanager:{self.region}:{self.account}:secret:"
            f"{p.resource_prefix}-{p.environment}/*/integration/*"
        )

    def _connector_hooks_queue_arn_pattern(self) -> str:
        p = self._props
        return (
            f"arn:aws:sqs:{self.region}:{self.account}:"
            f"{p.resource_prefix}-{p.environment}-connector-*-hooks.fifo"
        )

    def _bus_arn(self) -> str:
        return f"arn:aws:events:{self.region}:{self.account}:event-bus/{self._props.event_bus_name}"

    def _grant_ingress(self, fn) -> None:
        table = self._table.table
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="WebhooksTable",
                actions=[
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                ],
                resources=[table.table_arn],
            )
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadEndpointSecrets",
                actions=["secretsmanager:GetSecretValue"],
                resources=[self._secret_arn_pattern()],
            )
        )
        # Connector endpoints (webhook-triggered ingest on live TAMS sources): read the
        # connector's key to verify the store's x-api-key, and send the hint to the
        # connector's own hooks FIFO queue. The glob cannot tell one connector's queue
        # from another's; the endpoint record (written only by the connectors service)
        # names the queue and the ingress re-checks it against the record's connector.
        # Each key secret's resource policy also denies every other principal.
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadConnectorWebhookKeys",
                actions=["secretsmanager:GetSecretValue"],
                resources=[self._connector_key_arn_pattern()],
            )
        )
        # A Box connector endpoint verifies Box's signature with the two signing keys a
        # person typed into the Box Integration's secret (profile ``box``). Only secrets
        # of provider ``box`` are readable: the integrations service tags each one with
        # its provider, and the endpoint record (written only by the connectors service,
        # which checks the ARN names this tenant's Integration) names which one.
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadBoxIntegrationSecrets",
                actions=["secretsmanager:GetSecretValue"],
                resources=[self._integration_secret_arn_pattern()],
                conditions={
                    "StringEquals": {"secretsmanager:ResourceTag/integration_provider": "box"}
                },
            )
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="SendConnectorHints",
                actions=["sqs:SendMessage"],
                resources=[self._connector_hooks_queue_arn_pattern()],
            )
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="PublishWebhookReceived",
                actions=["events:PutEvents"],
                resources=[self._bus_arn()],
            )
        )
        # Put and tag under webhooks/ only, and no read: the ingress never needs a body back.
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="PutWebhookBodies",
                actions=["s3:PutObject", "s3:PutObjectTagging"],
                resources=[f"{self._bucket_arn}/{WebhooksService.BODY_PREFIX}*"],
            )
        )
        self._body_key.grant_encrypt(fn.function)

    def _create_hooks_api(self) -> apigateway.RestApi:
        p = self._props
        cfg = p.webhooks
        access_logs = logs.LogGroup(
            self,
            "HooksAccessLogs",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
        )
        api = apigateway.RestApi(
            self,
            "HooksApi",
            rest_api_name=f"{p.resource_prefix}-{p.environment}-hooks",
            description="Inbound webhooks — authenticated per endpoint by the ingress Lambda",
            endpoint_types=[apigateway.EndpointType.REGIONAL],
            # Every body arrives base64 so signatures are checked over the exact bytes.
            binary_media_types=["*/*"],
            cloud_watch_role=False,
            deploy_options=apigateway.StageOptions(
                stage_name="v1",
                throttling_rate_limit=cfg.stage_rate_limit_rps,
                throttling_burst_limit=cfg.stage_burst_limit,
                access_log_destination=apigateway.LogGroupLogDestination(access_logs),
                access_log_format=apigateway.AccessLogFormat.json_with_standard_fields(
                    caller=False,
                    http_method=True,
                    ip=True,
                    protocol=True,
                    request_time=True,
                    resource_path=True,
                    response_length=True,
                    status=True,
                    user=False,
                ),
                # Never log request/response payloads: bodies carry customer data and
                # some senders put secrets in headers.
                data_trace_enabled=False,
                logging_level=apigateway.MethodLoggingLevel.ERROR,
                metrics_enabled=True,
            ),
        )
        hooks = api.root.add_resource(WebhooksService.HOOKS_PATH)
        endpoint = hooks.add_resource("{endpointId}")
        endpoint.add_method(
            "POST",
            apigateway.LambdaIntegration(self._ingress.function, proxy=True),
            authorization_type=apigateway.AuthorizationType.NONE,
            # Bodies are arbitrary sender payloads (validated by the endpoint's own
            # mapping), so only the path parameter is validated here.
            request_parameters={"method.request.path.endpointId": True},
            request_validator_options=apigateway.RequestValidatorOptions(
                request_validator_name="hooks-path", validate_request_parameters=True
            ),
        )
        return api

    def _create_custom_domain(self, domain: ResolvedHooksDomain) -> str:
        zone = None
        if domain.hosted_zone_id:
            zone = route53.HostedZone.from_hosted_zone_attributes(
                self,
                "HooksZone",
                hosted_zone_id=domain.hosted_zone_id,
                zone_name=domain.hosted_zone_name or "",
            )
        if domain.certificate_arn:
            certificate = acm.Certificate.from_certificate_arn(
                self, "HooksCertificate", domain.certificate_arn
            )
        else:
            certificate = acm.Certificate(
                self,
                "HooksCertificate",
                domain_name=domain.domain_name,
                validation=acm.CertificateValidation.from_dns(zone),
            )
        custom = apigateway.DomainName(
            self,
            "HooksDomain",
            domain_name=domain.domain_name,
            certificate=certificate,
            endpoint_type=apigateway.EndpointType.REGIONAL,
            security_policy=apigateway.SecurityPolicy.TLS_1_2,
        )
        custom.add_base_path_mapping(self._hooks_api, stage=self._hooks_api.deployment_stage)
        if zone is not None:
            route53.ARecord(
                self,
                "HooksAlias",
                zone=zone,
                record_name=domain.domain_name,
                target=route53.RecordTarget.from_alias(route53_targets.ApiGatewayDomain(custom)),
            )
        else:
            cdk.CfnOutput(
                self,
                "HooksDnsTarget",
                value=custom.domain_name_alias_domain_name,
                description=f"Point {domain.domain_name} (CNAME/ALIAS) at this target",
            )
        return f"https://{domain.domain_name}"

    def _create_waf(self) -> None:
        p = self._props
        log_group = logs.LogGroup(
            self,
            "HooksWafLogs",
            log_group_name=f"aws-waf-logs-{p.resource_prefix}-{p.environment}-hooks",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
        )
        acl = wafv2.CfnWebACL(
            self,
            "HooksWaf",
            default_action=wafv2.CfnWebACL.DefaultActionProperty(allow={}),
            scope="REGIONAL",
            visibility_config=waf_rules.web_acl_visibility(
                f"{p.resource_prefix}-{p.environment}-hooks-waf"
            ),
            rules=[
                # Azure Event Grid sends no User-Agent, so the Common Rule Set refused its
                # subscription check (403) and the customer's deployment failed. The rule
                # is counted here and enforced by HooksNoUserAgent for every other sender.
                *waf_rules.managed_baseline_rules(
                    metric_suffix="Hooks",
                    common_extra_count_overrides=(waf_rules.NO_USER_AGENT_RULE,),
                ),
                waf_rules.ip_reputation_rule(4),
                waf_rules.rate_limit_rule(
                    "HooksPerIpRateLimit", 5, p.webhooks.waf_rate_limit_per_5min
                ),
                waf_rules.no_user_agent_rule(
                    "HooksNoUserAgent", 6, unless_header=WebhooksService.EVENT_GRID_HEADER
                ),
            ],
        )
        wafv2.CfnLoggingConfiguration(
            self,
            "HooksWafLogging",
            resource_arn=acl.attr_arn,
            log_destination_configs=[log_group.log_group_arn],
            # WAF logs every request header by default. A TAMS store sends its key as
            # ``x-api-key``; other senders put bearer tokens in ``authorization``.
            # Redacted, the log keeps the header's presence, never its value.
            redacted_fields=[
                wafv2.CfnLoggingConfiguration.FieldToMatchProperty(single_header={"Name": name})
                for name in WebhooksService.WAF_REDACTED_HEADERS
            ],
        )
        association = wafv2.CfnWebACLAssociation(
            self,
            "HooksWafAssociation",
            resource_arn=(
                f"arn:aws:apigateway:{self.region}::/restapis/"
                f"{self._hooks_api.rest_api_id}/stages/{self._hooks_api.deployment_stage.stage_name}"
            ),
            web_acl_arn=acl.attr_arn,
        )
        association.node.add_dependency(self._hooks_api.deployment_stage)

    def _create_management_api(self, factory: LambdaFactory, layer):
        p = self._props
        rest_api = BaseApiGateway.import_rest_api(
            self,
            "SharedApi",
            resource_prefix=p.resource_prefix,
            environment=p.environment,
            deploy_time=True,
        )
        authorizer_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.api_gateway_authorizer_id(p.resource_prefix, p.environment)
        )
        api = factory.api_function(
            "WebhooksApi",
            entry="backend/src/webhooks/api",
            resource_path="webhooks",
            rest_api=rest_api,
            authorizer_id=authorizer_id,
            description="Webhooks management API — endpoints, secrets, deliveries, settings",
            domain_layer=layer,
            exclude=_EXCLUDE,
            environment_variables={
                **self._common_env(),
                "WEBHOOKS_BASE_URL": self._base_url,
                # With RESOURCE_PREFIX, ENVIRONMENT and AWS_REGION: what a connector
                # endpoint's queue URL and key-secret ARN must be.
                "AWS_ACCOUNT_ID": self.account,
            },
        )
        self._table.table.grant_read_write_data(api.function)
        api.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                sid="QueryWebhookIndexes",
                actions=["dynamodb:Query"],
                resources=[f"{self._table.table.table_arn}/index/*"],
            )
        )
        api.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                sid="ManageEndpointSecrets",
                actions=[
                    "secretsmanager:CreateSecret",
                    "secretsmanager:DescribeSecret",
                    "secretsmanager:GetSecretValue",
                    "secretsmanager:PutSecretValue",
                    "secretsmanager:DeleteSecret",
                    "secretsmanager:TagResource",
                ],
                resources=[self._secret_arn_pattern()],
            )
        )
        api.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                sid="PublishWebhookEvents",
                actions=["events:PutEvents"],
                resources=[self._bus_arn()],
            )
        )
        api.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadWebhookBodies",
                actions=["s3:GetObject"],
                resources=[f"{self._bucket_arn}/{WebhooksService.BODY_PREFIX}*"],
            )
        )
        self._body_key.grant_decrypt(api.function)
        return api

    def _create_events_worker(self, factory: LambdaFactory, layer, observability):
        p = self._props
        managed = ManagedQueue(
            self,
            "WebhookEvents",
            ManagedQueueProps(
                name="webhooks-events",
                environment=p.environment,
                resource_prefix=p.resource_prefix,
                domain="webhooks",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=p.removal_policy,
            ),
        )
        worker = factory.worker_function(
            "EventsWorkerFn",
            entry="backend/src/webhooks/workers/events",
            handler="handler.handler",
            function_name="webhooks-events-worker",
            description="Webhooks events — endpoint lifecycle from pipeline events; run status",
            domain_layer=layer,
            exclude=_EXCLUDE,
            environment_variables=self._common_env(),
        )
        worker.function.add_event_source(
            lambda_events.SqsEventSource(
                managed.queue, batch_size=10, report_batch_item_failures=True
            )
        )
        self._table.table.grant_read_write_data(worker.function)
        worker.add_to_role_policy(
            iam.PolicyStatement(
                sid="QueryWebhookIndexes",
                actions=["dynamodb:Query"],
                resources=[f"{self._table.table.table_arn}/index/*"],
            )
        )
        worker.add_to_role_policy(
            iam.PolicyStatement(
                sid="RevokeEndpointSecrets",
                actions=["secretsmanager:DeleteSecret", "secretsmanager:DescribeSecret"],
                resources=[self._secret_arn_pattern()],
            )
        )
        bus = events.EventBus.from_event_bus_name(self, "AppBus", p.event_bus_name)
        app_bus_rule(
            self,
            "PipelineLifecycleRule",
            event_bus=bus,
            event_pattern=events.EventPattern(
                source=["media-lake.pipelines"],
                detail_type=["PipelineDeployed", "PipelineToggled", "PipelineDeleted"],
            ),
            targets=[AppBusTarget.queue(managed.queue)],
        )
        app_bus_rule(
            self,
            "WebhookRunStatusRule",
            event_bus=bus,
            event_pattern=events.EventPattern(
                source=["media-lake.pipelines"],
                detail_type=["ExecutionStarted", "TriggerRejected"],
                detail={"trigger_source": [WebhooksService.TRIGGER_SOURCE]},
            ),
            targets=[AppBusTarget.queue(managed.queue)],
        )
        return worker

    # ------------------------------------------------------------------ properties

    @property
    def table(self):
        return self._table.table

    @property
    def hooks_api(self) -> apigateway.RestApi:
        return self._hooks_api

    @property
    def base_url(self) -> str:
        return self._base_url
