"""Configuration Service stack for Media Lake.

Self-contained service stack that owns:
- Config DynamoDB table (tenants, system settings, collection types)
- Config API Lambda (/config)
- Default tenant initialization via AwsCustomResource
- SatelliteSupport construct (satellite region/account management)

Cross-stack table references use deterministic ResourceNames.table_name()
instead of SSM lookups. Non-table SSM references (API Gateway, authorizer)
still use SSM Parameter Store.

"""

import hashlib
from dataclasses import dataclass
from pathlib import Path

from aws_cdk import Aws, CfnOutput, CustomResource, Duration, RemovalPolicy, Stack
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm

from config import ConfigManager
from constants import CloudWatch, EnvVars, Lambda, LambdaLayers, ResourceNames, SSMPaths
from constants import SearchService as SearchSvcConst
from constructs._cdk import Construct
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.compute.custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)
from constructs.compute.python_lambda import PythonLambdaConstruct
from constructs.core import ManagedQueue, ManagedQueueProps, import_observability
from constructs.data.app_bus import AppBusTarget, app_bus_rule
from constructs.domain.satellite_support import (
    SatelliteSupport,
    SatelliteSupportProps,
    _attachment_index_read,
    _runtime_table_name,
)
from constructs.edge.rest_api import BaseApiGateway


@dataclass
class ConfigServiceStackProps:
    """Properties for ConfigServiceStack."""

    environment: str
    resource_prefix: str
    event_bus_name: str
    vpc: ec2.IVpc | None = None
    lambda_sg: ec2.ISecurityGroup | None = None
    log_retention: logs.RetentionDays | None = None
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class ConfigServiceStack(Stack):
    """Configuration Service stack.

    Fully self-contained. Looks up the shared API Gateway and authorizer
    from SSM. Creates its own DynamoDB table, Lambda, and initializes
    the default tenant.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: ConfigServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self._props = props

        # Import shared API Gateway from SSM (deploy-time resolution for fresh deploy support)
        self._rest_api = BaseApiGateway.import_rest_api(
            self,
            "SharedApi",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            deploy_time=True,
        )

        # Shared authorizer ID from SSM (created once in ApiStack)
        self._authorizer_id = self._create_authorizer()

        # Domain layer lookup
        self._config_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            domain_name="config",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

        # Create config DynamoDB table
        self._config_table = self._create_config_table()

        # Create config API Lambda
        self._create_config_api()

        # Create SatelliteSupport construct (satellite region/account management)
        self._create_satellite_support()

        # Initialize default tenant and system collection types
        self._initialize_defaults()

        # API deployment
        self._create_api_deployment()

        self._create_outputs()

    def _create_authorizer(self) -> str:
        """Look up the shared authorizer ID from SSM.

        The authorizer is created once in ApiStack and its ID is published
        to SSM. Service stacks reference this single authorizer via L1
        CfnMethod overrides to avoid creating duplicate authorizer resources.

        Returns:
            Authorizer ID string for use with ApiLambdaProps.authorizer_id.
        """
        return ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_authorizer_id(
                self._props.resource_prefix, self._props.environment
            ),
        )

    def _create_binding_projector(self, factory: LambdaFactory) -> PythonLambdaConstruct:
        """Writes Config's copy of an activated binding revision.

        Not in the VPC and on no OpenSearch role: it only writes DynamoDB. The mapping work and
        the index call already happened in Search; this records the authoring view of them.
        """
        worker = factory.worker_function(
            "BindingRevisionProjectorFn",
            entry="backend/src/config/workers/project_binding_revision",
            handler="handler.handler",
            function_name="config-binding-projector",
            description=(
                "Projects activated binding revisions into Config's store so the field "
                "catalog and the publish gate see fields bound after deploy"
            ),
            domain_layer=self._config_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "api/**"],
            environment_variables={
                "CONFIG_TABLE_NAME": self._config_table.table_name,
            },
        )
        self._config_table.grant_read_write_data(worker.function)
        return worker

    def _create_tenant_erasure_worker(self, factory: LambdaFactory) -> PythonLambdaConstruct:
        """Erase a deleted tenant's rows in the config table (``workers/tenant_erasure``).

        ``TenantDeletionRequested`` -> managed queue (DLQ + alarms) -> worker, then a
        ``TenantDataErased{domain: config}`` ack for audit's erasure verification. The worker
        has its own role: the config table (a prefix sweep with a checkpoint row), the queue
        it continues on, and the ack. A tenant too large for one invocation queues the same
        event again.
        """
        from constructs.data.buffered_subscription import (
            BufferedSubscription,
            BufferedSubscriptionProps,
        )

        props = self._props
        fn = factory.worker_function(
            "ConfigTenantErasureFn",
            entry="backend/src/config/workers/tenant_erasure",
            handler="handler.handler",
            function_name="config-tenant-erasure",
            description="Tenant erasure: deletes a deleted tenant's config rows",
            domain_layer=self._config_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "api/**"],
            environment_variables={"CONFIG_TABLE_NAME": self._config_table.table_name},
        )
        self._config_table.grant_read_write_data(fn.function)
        bus = events.EventBus.from_event_bus_name(self, "TenantErasureBus", props.event_bus_name)
        bus.grant_put_events_to(fn.function)
        observability = import_observability(
            self,
            "TenantErasureObservability",
            environment=props.environment,
            resource_prefix=props.resource_prefix,
        )
        subscription = BufferedSubscription(
            self,
            "TenantErasureSubscription",
            BufferedSubscriptionProps(
                name="config-tenant-erasure",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="config",
                event_bus=bus,
                event_pattern=events.EventPattern(
                    source=["media-lake.tenants"], detail_type=["TenantDeletionRequested"]
                ),
                function=fn.function,
                observability=observability,
                batch_size=1,
                max_concurrency=2,
                max_receive_count=20,
            ),
        )
        subscription.queue.grant_send_messages(fn.function)
        fn.function.add_environment("ERASURE_QUEUE_URL", subscription.queue.queue_url)
        return fn

    def _wire_binding_projection_events(self) -> None:
        """Route `ProjectionRevisionActivated` -> SQS -> Config's binding projector."""
        if not self._props.event_bus_name:
            return
        observability = import_observability(
            self,
            "BindingProjectorObservability",
            environment=self._props.environment,
            resource_prefix=self._props.resource_prefix,
        )
        queue = ManagedQueue(
            self,
            "ConfigBindingProjection",
            ManagedQueueProps(
                name="config-binding-projection",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="config",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=self._props.removal_policy,
            ),
        ).queue
        self._binding_projector.function.add_event_source(
            lambda_events.SqsEventSource(queue, batch_size=10, report_batch_item_failures=True)
        )
        app_bus_rule(
            self,
            "BindingRevisionActivatedRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "BindingProjectionBus", self._props.event_bus_name
            ),
            description="Routes activated binding revisions to Config's authoring store",
            event_pattern=events.EventPattern(
                source=[SearchSvcConst.EVENT_SOURCE],
                detail_type=[SearchSvcConst.EventTypes.PROJECTION_REVISION_ACTIVATED],
            ),
            targets=[AppBusTarget.queue(queue)],
        )

    def _create_config_table(self) -> dynamodb.ITable:
        """Create the config DynamoDB table."""
        from constructs.data.tables import (
            DynamoDBTable,
            DynamoDBTableProps,
            GSIConfig,
        )

        table_construct = DynamoDBTable(
            self,
            "ConfigTable",
            props=DynamoDBTableProps(
                table_name="config",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                enable_streams=True,
                stream_view_type=dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
                removal_policy=self._props.removal_policy,
                ssm_path_prefix=f"/{self._props.resource_prefix}/{self._props.environment}/config",
                # GSI1 — the search-index access pattern the Indexes domain has
                # always written for and queried on:
                #   GSI1PK = TENANT#{tenant}#INDEX_TYPE#{type}
                #   GSI1SK = STATUS#{status}#{id}
                # ``SearchIndexRepository.list_indexes`` sets
                # ``IndexName="GSI1"`` whenever an index_type is supplied, and
                # both the bootstrap seeder and every write stamp the keys — but
                # the index itself was never declared, so every type-filtered
                # call failed with "The table does not have the specified index:
                # GSI1". Found live: the store-embeddings node's index resolution
                # (GET /indexes/search-indexes/resolve) is the first caller that
                # reaches this path on a fresh deployment.
                global_secondary_indexes=[GSIConfig(index_name="GSI1")],
            ),
        )
        return table_construct.table

    def _create_config_api(self) -> None:
        """Create the Config API Lambda."""
        # Deterministic cross-stack table name (no SSM lookup needed)
        _cm = ConfigManager(project_root=Path(__file__).parent.parent)
        _cfg = _cm.get_config(self._props.environment)
        _rp = _cfg.deployment.resource_prefix

        users_table_name = ResourceNames.table_name("users", self._props.environment, _rp)

        factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                event_bus_name=self._props.event_bus_name,
            ),
        )

        self._config_api = factory.api_function(
            "ConfigApi",
            entry="backend/src/config/api",
            handler="handler.handler",
            resource_path="config",
            rest_api=self._rest_api,
            authorizer_id=self._authorizer_id,
            description="Configuration Service API",
            domain_layer=self._config_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                "CONFIG_TABLE_NAME": self._config_table.table_name,
                # The satellite decommission route's runtime-model location guard.
                "MODELS_RUNTIME_TABLE_NAME": _runtime_table_name(self._props),
                "USERS_TABLE_NAME": users_table_name,
                "MEDIA_LAKE_ACCOUNT_ID": self.account,
                "PRIMARY_REGION": self.region,
                "RESOURCE_PREFIX": _rp,
                # Schema Service, for the Search Profile field catalog: an author
                # must be able to bind any field Schema DECLARES, not only the
                # subset a projection revision has activated. Read at CONFIG time
                # only — the search query path never calls Schema.
                #
                # Derived from SSM rather than `self._rest_api.url`: the RestApi
                # here is IMPORTED, so it has no deployment stage and `.url` fails
                # synth outright. No /v1 split — the base URL carries the stage and
                # the gateway appends bare resource paths.
                EnvVars.PLATFORM_API_BASE_URL: ssm.StringParameter.value_for_string_parameter(
                    self,
                    SSMPaths.api_gateway_rest_api_endpoint(
                        self._props.resource_prefix, self._props.environment
                    ),
                ),
            },
        )

        self._config_table.grant_read_write_data(self._config_api.function)
        for statement in _attachment_index_read(self, self._props):
            self._config_api.function.add_to_role_policy(statement)

        # Binding-revision projection: Config's own copy of the activated bindings, which the
        # field catalog and the publish gate's capability ceiling both read. Without it a field
        # bound after deploy is invisible to authoring — the picker cannot offer it and the
        # gate has no ceiling to check it against.
        self._binding_projector = self._create_binding_projector(factory)
        self._wire_binding_projection_events()
        self._tenant_erasure = self._create_tenant_erasure_worker(factory)

        # Least-privilege PutEvents on the shared bus, scoped to that bus ARN
        # rather than "*". Publishing a Search Profile's lifecycle is what lets
        # the Search service project it locally instead of calling Config on the
        # query path, so without this grant profiles would publish successfully
        # and then never reach Search — a silent staleness.
        if self._props.event_bus_name:
            self._config_api.lambda_construct.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["events:PutEvents"],
                    resources=[
                        f"arn:aws:events:{self.region}:{self.account}:"
                        f"event-bus/{self._props.event_bus_name}"
                    ],
                )
            )

        # Resolve asset schemas from the Schema Service through the shared API
        # Gateway (IAM SigV4), for the Search Profile field catalog. Scoped to the
        # single resolve route — not `schemas/*` — because that is the only call
        # this service makes, and a broader grant would let a Config compromise
        # reach every schema mutation.
        #
        # CONFIG PATH ONLY. The search query path resolves profiles from Search's
        # own event-fed projection and never calls Schema, so a Schema
        # outage degrades profile authoring and leaves search working.
        self._config_api.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    # V2 paths (``infra/schema_gateway.py``): the compiled artifact by
                    # block id + major, and the asset-block list that backs the picker.
                    # Named ``GET /v1/schemas/asset-schemas/*/resolve`` until the V1
                    # surface was deleted.
                    f"arn:aws:execute-api:{self.region}:{self.account}:"
                    "*/*/GET/v1/schemas/blocks/*/versions/*/artifact",
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/v1/schemas/blocks",
                    # The Semantic channels picker (infra/indexes_gateway.py) — list only.
                    f"arn:aws:execute-api:{self.region}:{self.account}:"
                    "*/*/GET/v1/indexes/vector-indexes",
                ],
            )
        )

        # Grant read/write to Users table for tenant member management
        self._config_api.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                    "dynamodb:DeleteItem",
                    "dynamodb:Query",
                ],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{users_table_name}",
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{users_table_name}/index/*",
                ],
            )
        )

        # Grant STS AssumeRole for cross-account trust validation
        self._config_api.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["sts:AssumeRole"],
                resources=[
                    "arn:aws:iam::*:role/MediaLakeTrustRole",
                    "arn:aws:iam::*:role/ml*-MediaLakeTrustRole",
                    # The name the onboarding template creates (cf_template_generator).
                    f"arn:aws:iam::*:role/{self._props.resource_prefix}-{self._props.environment}-MediaLakeTrustRole",
                ],
            )
        )

    def _create_satellite_support(self) -> None:
        """Create SatelliteSupport construct for satellite region/account management.

        Provisions primary-side infrastructure: IAM role, Step Functions state machine,
        worker Lambdas (provisioning, layer sync, artifact sync, CF template generator),
        and EventBridge rules.

        """
        _cm = ConfigManager(project_root=Path(__file__).parent.parent)
        _cfg = _cm.get_config(self._props.environment)
        _rp = _cfg.deployment.resource_prefix

        self._satellite_support = SatelliteSupport(
            self,
            "SatelliteSupport",
            props=SatelliteSupportProps(
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                event_bus_name=self._props.event_bus_name,
                config_table=self._config_table,
                config_domain_layer=self._config_domain_layer,
                vpc=self._props.vpc,
                lambda_sg=self._props.lambda_sg,
                log_retention=self._props.log_retention,
            ),
        )

        # Grant Config API Lambda permission to start Step Functions executions
        # on the satellite manager state machine (PROVISION/DECOMMISSION/SYNC)
        self._satellite_support.state_machine.grant_start_execution(self._config_api.function)

        # Pass the state machine ARN to the Config API Lambda as an env var
        self._config_api.function.add_environment(
            "SATELLITE_MANAGER_STATE_MACHINE_ARN",
            self._satellite_support.state_machine.state_machine_arn,
        )

        # Pass the CF Template Generator Lambda ARN and grant invoke permission
        self._config_api.function.add_environment(
            "CF_TEMPLATE_GENERATOR_ARN",
            self._satellite_support.cf_template_generator.function.function_arn,
        )
        self._satellite_support.cf_template_generator.function.grant_invoke(
            self._config_api.function
        )

    def _initialize_defaults(self) -> None:
        """Seed the default tenant's resources via the tenant seed registry.

        Replaces the former hand-written inline ``AwsCustomResource`` PutItems
        (default tenant CONFIG row + three collection types) with a proper seed
        Lambda that drives ``shared_utilities.system_seed_registry`` — the SAME
        single source of truth the runtime provisioning worker uses for new
        tenants, so the two paths can never drift. The custom resource:

        * seeds the ``default`` tenant on Create;
        * on Update (triggered by a ``DefinitionsHash`` change over the registry's
          definition fingerprints) force-overwrites the default tenant's system
          rows and reconciles every other provisioned tenant — closing the
          silent-no-update gap for config/collection-type seeds (mirrors
          ``seed_permission_sets``).
        """
        resource_prefix = self._props.resource_prefix
        log_retention = CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS)

        handler_path = Path(__file__).parent.parent / "custom_resources" / "seed_tenant_resources"

        # Content hash over BOTH the registry and the provider definitions, so a
        # change to either the framework or the seeded data re-invokes the seed.
        shared_utils_dir = (
            Path(__file__).parent.parent.parent
            / "layers"
            / "shared-utilities"
            / "python"
            / "shared_utilities"
        )
        definitions_hash = hashlib.sha256(
            (shared_utils_dir / "system_seed_registry.py").read_bytes()
            + (shared_utils_dir / "system_config_seeds.py").read_bytes()
        ).hexdigest()[:16]

        seed_log_group = logs.LogGroup(
            self,
            "SeedTenantResourcesLogGroup",
            log_group_name=(
                f"/aws/lambda/{resource_prefix}-{self._props.environment}-tenant-resources-seed"
            ),
            retention=log_retention,
            removal_policy=RemovalPolicy.DESTROY,
        )

        shared_utils_layer = self._lookup_shared_utilities_layer()
        powertools_layer = self._lookup_powertools_layer()

        seed_fn = lambda_.Function(
            self,
            "SeedTenantResourcesFn",
            function_name=(f"{resource_prefix}-{self._props.environment}-tenant-resources-seed"),
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="handler.handler",
            code=lambda_.Code.from_asset(str(handler_path)),
            layers=[powertools_layer, shared_utils_layer],
            timeout=Duration.minutes(5),
            memory_size=Lambda.Memory.API_LIGHT,
            description="Seeds tenant resources (config, collection types, ...) on deployment",
            log_group=seed_log_group,
            environment={
                "POWERTOOLS_SERVICE_NAME": "tenant-resources-seed",
                "POWERTOOLS_LOG_LEVEL": "INFO",
            },
        )

        self._config_table.grant_read_write_data(seed_fn)

        provider = CustomResourceProvider(
            self,
            "SeedTenantResourcesProvider",
            props=CustomResourceProviderProps(
                handler=seed_fn,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )

        CustomResource(
            self,
            "SeedTenantResourcesCR",
            service_token=provider.service_token,
            properties={
                "DefaultTenantId": "default",
                "DefinitionsHash": definitions_hash,
                # Table names keyed by the provider table env vars the handler
                # resolves against ``ctx.tables``.
                "CONFIG_TABLE_NAME": self._config_table.table_name,
            },
        )

    def _lookup_shared_utilities_layer(self) -> lambda_.ILayerVersion:
        """Resolve the shared-utilities layer ARN from SSM for the seed Lambda."""
        ssm_path = LambdaLayers.SSMPaths.layer_arn(
            resource_prefix=self._props.resource_prefix,
            layer_name="shared-utilities",
            python_version=Lambda.PYTHON_VERSION,
            architecture="arm64",
            environment=self._props.environment,
        )
        layer_arn = ssm.StringParameter.value_for_string_parameter(self, ssm_path)
        return lambda_.LayerVersion.from_layer_version_arn(
            self, "SeedTenantResourcesSharedUtilsLayer", layer_arn
        )

    def _lookup_powertools_layer(self) -> lambda_.ILayerVersion:
        """Resolve the AWS Powertools Python managed layer for the seed Lambda.

        ``shared_utilities/__init__`` imports ``aws_lambda_powertools`` at module
        level and the shared-utilities layer does not bundle it, so a raw
        ``lambda_.Function`` needs the managed Powertools layer attached
        explicitly (the LambdaFactory base attaches it automatically; a bare
        Function does not).
        """
        layer_arn = Lambda.powertools_layer_arn(region=Aws.REGION, architecture="arm64")
        return lambda_.LayerVersion.from_layer_version_arn(
            self, "SeedTenantResourcesPowertoolsLayer", layer_arn
        )

    def _create_api_deployment(self) -> None:
        """Trigger an API Gateway deployment with retry + jitter."""
        from constructs.edge.api_deployment import ApiDeploymentTrigger

        deps = [self._config_api] if self._config_api else []
        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
            stack_label="ConfigServiceStack",
            depends_on=deps,
        )

    def _create_outputs(self) -> None:
        CfnOutput(
            self,
            "ConfigTableName",
            value=self._config_table.table_name,
            description="Config DynamoDB table name",
        )
        if self._config_api:
            CfnOutput(
                self,
                "ConfigApiFunctionArn",
                value=self._config_api.function.function_arn,
                description="Config API Lambda function ARN",
            )
        if self._satellite_support:
            CfnOutput(
                self,
                "SatelliteManagerStateMachineArn",
                value=self._satellite_support.state_machine.state_machine_arn,
                description="Satellite Region Manager Step Functions state machine ARN",
            )

    @property
    def config_table(self) -> dynamodb.ITable:
        return self._config_table

    @property
    def satellite_support(self) -> SatelliteSupport:
        """The SatelliteSupport construct for satellite region/account management."""
        return self._satellite_support
