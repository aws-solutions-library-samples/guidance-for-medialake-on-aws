"""CDK stack for the Templates Service.

Deploys:
- Templates DynamoDB table (PK=TENANT#{id} / SK + GSI4, DynamoDB Streams)
- Template imports DynamoDB table (PK=TENANT#{id} / SK, TTL, no GSIs, no Streams)
- Templates API Lambda (/templates) with OpenSearch + S3 access
- Publisher worker Lambda (direct/async invocation for publish pipeline)
- OpenSearch Projector worker Lambda (DynamoDB Streams → ml-templates index)
- IAM permissions and the API Gateway deployment trigger

Cross-stack references use SSM Parameter Store lookups. The Templates Service
owns its DynamoDB table (DataPlaneStack owns only shared stateful resources).

"""

from dataclasses import dataclass
from typing import Any

from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_destinations as lambda_destinations
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm
from aws_cdk import aws_stepfunctions as sfn
from aws_cdk import aws_stepfunctions_tasks as tasks

from constants import Application, EnvVars, SSMPaths, TemplatesService
from constants import OpenSearch as OsConst
from constructs._cdk import Construct
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.compute.opensearch_client_layer import OpenSearchClientLayerConstruct
from constructs.compute.python_lambda import PythonLambdaConstruct
from constructs.core import (
    ManagedDeadLetterQueue,
    ManagedDeadLetterQueueProps,
    core_vpc_subnet_attributes,
)
from constructs.core.role_import import import_same_account_role
from constructs.data.app_bus import AppBusTarget, app_bus_rule
from constructs.data.tables import DynamoDBTable, DynamoDBTableProps, GSIConfig
from constructs.edge.rest_api import BaseApiGateway

#: How often the import machine checks a model it is waiting for. Must equal
#: ``CHECK_INTERVAL_SECONDS`` in ``backend/src/templates/domain/model_wait.py``; the
#: wait limit itself is enforced by the task, which counts from its first check.
MODEL_CHECK_INTERVAL_SECONDS = 30
#: The ``mode`` of the pass after the model wait. Must equal ``MODELS_PASS`` in the import
#: task handler; a mismatch would make that pass act on every row.
MODELS_PASS_MODE = "models"


@dataclass
class TemplatesServiceStackProps:
    """Properties for TemplatesServiceStack.

    All cross-stack values are looked up from SSM at synth/deploy time.
    """

    environment: str
    resource_prefix: str
    event_bus_name: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class TemplatesServiceStack(Stack):
    """Templates Service stack — owns /templates API resource and the templates table.

    Self-contained; looks up shared resources from SSM Parameter Store.
    Creates the API Lambda, publisher worker, and OpenSearch projector worker.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: TemplatesServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self._props = props

        # --- Service-owned stateful resources ---
        self._templates_table_construct = self._create_templates_table()
        self._templates_table = self._templates_table_construct.table
        self._imports_table_construct = self._create_imports_table()
        self._imports_table = self._imports_table_construct.table

        # --- SSM lookups for shared infrastructure ---
        self._setup_shared_infrastructure()

        # --- Workers ---
        self._publisher = self._create_publisher_worker()
        self._projector = self._create_projector_worker()
        self._import_task = self._create_import_task_worker()
        self._rollback_task = self._create_rollback_task_worker()
        self._lineage_events = self._create_lineage_events_worker()
        self._deprovision_tenant = self._create_deprovision_tenant_worker()

        # --- Orchestration (must precede the API, which starts both machines) ---
        self._import_state_machine = self._create_import_state_machine()
        self._rollback_state_machine = self._create_rollback_state_machine()

        # --- API Lambda ---
        self._api_lambda = self._create_api()

        # --- API Gateway deployment trigger ---
        from constructs.edge.api_deployment import ApiDeploymentTrigger

        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            stack_label="TemplatesServiceStack",
            depends_on=[self._api_lambda],
        )

        # --- SSM exports + CFN outputs ---
        self._create_ssm_exports()
        self._create_outputs()

    # -----------------------------------------------------------------
    # Service-owned resources
    # -----------------------------------------------------------------

    def _create_templates_table(self) -> DynamoDBTable:
        """Templates catalog table — one GSI plus streams.

        The tenant re-key took this table from five GSIs to one:

        * ``GSI2 TENANT#`` became byte-identical to the base key ``TENANT#{id}``.
        * ``GSI5 IMPORTSTATE#`` was never written; import jobs get their own table.
        * ``GSI1 DOMAIN#`` and ``GSI3 KIND#`` were the catalog's only two
          *platform-wide* GSI reads, which a tenant-partitioned index cannot
          express — both access patterns moved to the OpenSearch projection.

        Release-date ordering (extension-versioning-release-contract) lives
        in the OpenSearch projection (``released_at``); a DynamoDB index for it
        was considered and dropped — it had no reader.
        """
        return DynamoDBTable(
            self,
            "TemplatesTable",
            props=DynamoDBTableProps(
                table_name=TemplatesService.TEMPLATES_TABLE,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[
                    GSIConfig(index_name="GSI4"),  # REGION# — availability, tenant-partitioned
                ],
                enable_streams=True,
                stream_view_type=dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
                removal_policy=self._props.removal_policy,
                ssm_path_prefix=(
                    f"/{self._props.resource_prefix}/{self._props.environment}/templates"
                ),
            ),
        )

    def _create_imports_table(self) -> DynamoDBTable:
        """Import-jobs table — no GSIs, no Streams, TTL on.

        Deliberately **not** the catalog table. The catalog is a library of immutable
        artifacts with a rebuildable OpenSearch read model; jobs are high-churn
        mutable operational records that expire. Sharing one table would put the
        catalog's Streams projector on every job write for a read model that does not
        want them, and would make one retention policy answer for both.

        **No Streams and no projector**: the imports list is a base-table query
        (``PK=TENANT#{t}``, ``SK begins_with IMPORTJOB#``, newest-first natively
        because the sort key embeds a millisecond timestamp), so there is no
        projection to keep in step and no window in which the list disagrees with
        the item.

        **No GSIs.** Status filtering happens in the handler over one tenant's page.
        The retired ``GSI5 IMPORTSTATE#`` on the catalog table was the index this
        table would otherwise inherit; it was dropped because a tenant-partitioned
        status index answers a question nobody asks across tenants.

        TTL is enabled here, but the attribute is written **only** at a job's
        terminal transition — so a job parked in ``awaiting_bindings``, which may
        wait on a human indefinitely, never expires while it is being waited on.
        """
        return DynamoDBTable(
            self,
            "TemplateImportsTable",
            props=DynamoDBTableProps(
                table_name=TemplatesService.TEMPLATE_IMPORTS_TABLE,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                time_to_live_attribute=TemplatesService.IMPORT_JOB_TTL_ATTRIBUTE,
                enable_streams=False,
                removal_policy=self._props.removal_policy,
                ssm_path_prefix=(
                    f"/{self._props.resource_prefix}/{self._props.environment}/templates/imports"
                ),
            ),
        )

    # -----------------------------------------------------------------
    # Shared infrastructure (VPC, layers, factory)
    # -----------------------------------------------------------------

    def _setup_shared_infrastructure(self) -> None:
        """Resolve shared infra from SSM and build the LambdaFactory."""
        props = self._props

        self._rest_api = BaseApiGateway.import_rest_api(
            self,
            "SharedApi",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            deploy_time=True,
        )
        self._authorizer_id = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_authorizer_id(props.resource_prefix, props.environment),
        )
        self._opensearch_endpoint = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.opensearch_endpoint(props.resource_prefix, props.environment)
        )
        templates_os_role_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.opensearch_category_role_arn(
                props.resource_prefix, props.environment, OsConst.CATEGORY_TEMPLATES
            ),
        )
        self._templates_os_role = import_same_account_role(
            self, "TemplatesOsRole", templates_os_role_arn
        )

        # Infrastructure (artifacts) bucket name
        self._infra_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.infrastructure_bucket_name(props.resource_prefix, props.environment),
        )

        # The shared REST API invoke URL, stage included. This is the ONE
        # cross-domain seam: the import task signs HTTPS requests to it so the
        # platform authorizer runs and each destination's own validation and
        # authorization execute unchanged. Destination paths are appended bare
        # (`/pipelines`), so the `/v1` stage must be part of this value — stripping it
        # the way the node middleware does would produce unmatched routes.
        self._api_gateway_endpoint = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_rest_api_endpoint(props.resource_prefix, props.environment),
        )

        # NOTE: the pipelines-api Lambda ARN lookup and its `lambda:InvokeFunction`
        # grant were removed with the synchronous import shim. Destination
        # calls now travel as SigV4 HTTPS to the shared API Gateway so the platform
        # authorizer runs — a direct invoke bypasses it, which is the whole point.

        # VPC + security group for OpenSearch reachability
        vpc_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_vpc_id(props.resource_prefix, props.environment)
        )
        lambda_sg_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_lambda_sg_id(props.resource_prefix, props.environment)
        )
        # One shared helper pairs each private subnet with the AZ it is
        # actually in, and uses all of them -- see constructs/core/vpc_import.py.
        _core_subnets = core_vpc_subnet_attributes(
            self, resource_prefix=props.resource_prefix, environment=props.environment
        )
        vpc = ec2.Vpc.from_vpc_attributes(
            self,
            "Vpc",
            vpc_id=vpc_id,
            **_core_subnets,
        )
        lambda_sg = ec2.SecurityGroup.from_security_group_id(self, "LambdaSg", lambda_sg_id)

        # Domain layer + OpenSearch client layer
        self._templates_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            domain_name="templates",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )
        self._opensearch_layer = OpenSearchClientLayerConstruct.from_ssm_lookup(
            self,
            "OsClientLayer",
            environment=props.environment,
            resource_prefix=props.resource_prefix,
        )

        # Shared LambdaFactory
        self._factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
                vpc=vpc,
                lambda_sg=lambda_sg,
            ),
        )

    # -----------------------------------------------------------------
    # Lambda functions
    # -----------------------------------------------------------------

    _EXCLUDE = ["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"]

    def _common_env(self) -> dict:
        props = self._props
        return {
            "TEMPLATES_TABLE_NAME": self._templates_table.table_name,
            "TEMPLATE_IMPORTS_TABLE_NAME": self._imports_table.table_name,
            # Retention window for terminal jobs (PRD OQ5 defers the number, not the
            # mechanism). Passed as configuration so settling it is not a code change.
            "IMPORT_JOB_TTL_DAYS": str(TemplatesService.IMPORT_JOB_TTL_DAYS),
            "TEMPLATES_ARTIFACTS_BUCKET": self._infra_bucket_name,
            "TEMPLATES_SEARCH_INDEX": TemplatesService.OPENSEARCH_INDEX,
            "OPENSEARCH_ENDPOINT": self._opensearch_endpoint,
            "OPENSEARCH_REGION": self.region,
            "RESOURCE_PREFIX": props.resource_prefix,
            # The deployment declares its environment to the availability
            # specification. Both are load-bearing rather than
            # informational: without them the service cannot verify a
            # `required_capabilities` or `min_platform_version` declaration and
            # must refuse the import as unverifiable, so every shipped package
            # that declares either would read as ineligible.
            "PLATFORM_CAPABILITIES": ",".join(TemplatesService.platform_capabilities()),
            "PLATFORM_VERSION": Application.PLATFORM_VERSION,
            # ENVIRONMENT is injected by the factory automatically
        }

    def _import_state_machine_arn(self) -> str:
        """Constructed ARN of the import machine, **not** a resource reference.

        This is load-bearing rather than stylistic. All four templates Lambdas share
        one *imported* execution role, so every ``add_to_role_policy`` and every
        ``grant_*`` lands on the same ``AWS::IAM::Policy`` resource. Handing the API
        Lambda a real reference to the state machine therefore produces a cycle:

            TemplatesApi → sharedRolePolicy → ImportStateMachine
                         → machineRolePolicy → ImportTask → sharedRolePolicy

        CloudFormation rejects that outright ("Template is undeployable"). Deriving
        the ARN from the deterministic state-machine name breaks the reference while
        keeping the policy resource concrete — the same trick the removed
        pipelines-api grant used, and for the same reason.
        """
        return self._state_machine_arn("templates-import")

    def _rollback_state_machine_arn(self) -> str:
        """Constructed ARN of the rollback machine — same reason, same trick."""
        return self._state_machine_arn("templates-rollback")

    def _state_machine_arn(self, suffix: str) -> str:
        props = self._props
        name = f"{props.resource_prefix}-{props.environment}-{suffix}"
        return f"arn:aws:states:{self.region}:{self.account}:stateMachine:{name}"

    def _create_api(self):
        """Create the Templates API Lambda (/templates resource)."""
        fn = self._factory.api_function(
            "TemplatesApi",
            entry="backend/src/templates/api",
            handler="handler.handler",
            resource_path="templates",
            rest_api=self._rest_api,
            authorizer_id=self._authorizer_id,
            domain_layer=self._templates_domain_layer,
            layers_extra=[self._opensearch_layer],
            execution_role=self._templates_os_role,
            vpc=True,
            exclude=self._EXCLUDE,
            environment_variables={
                **self._common_env(),
                # The API starts the import machine; it never reads it (the design forbids
                # any read path calling Step Functions). Constructed rather than
                # referenced — see _import_state_machine_arn.
                "IMPORT_STATE_MACHINE_ARN": self._import_state_machine_arn(),
                # Rollback runs on its own machine, started by the same route
                # module and constructed the same way for the same cycle reason.
                "ROLLBACK_STATE_MACHINE_ARN": self._rollback_state_machine_arn(),
                # The hydration route supersedes a stale hydrated resource in-process
                #: it OBSERVES the resource through the shared gateway to decide
                # whether the tenant has edited it, then DELETES it. Both go through
                # `DestinationClient`, which refuses to build a request without this —
                # so without it `observe()` returns status 0 with
                # "PLATFORM_API_BASE_URL is not configured", the modification gate reads that
                # as `modification_unknown` and retains, and a supersede can never
                # happen. Found on a dev environment: every one of the nine hydrated defaults
                # declined with `modification_unknown`, which reads identically in the
                # log to "the tenant edited it" and is not the same fact at all.
                EnvVars.PLATFORM_API_BASE_URL: self._api_gateway_endpoint,
            },
            description="Templates Service API Lambda — handles all /templates/* routes",
        )
        # DynamoDB read/write
        self._templates_table.grant_read_write_data(fn.function)
        # Import jobs — the API is their sole creator, and job creation is a
        # TransactWriteItems against this table, which ``grant_read_write_data``
        # covers (dynamodb:PutItem/UpdateItem include their transactional forms).
        self._imports_table.grant_read_write_data(fn.function)
        # S3 get/put/head on templates prefix
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="TemplatesArtifactsReadWrite",
                actions=["s3:GetObject", "s3:PutObject", "s3:HeadObject"],
                resources=[
                    f"arn:aws:s3:::{self._infra_bucket_name}/{TemplatesService.ARTIFACTS_PREFIX}*"
                ],
            )
        )
        # The IAM publish route writes release bodies through the same existence check.
        fn.function.add_to_role_policy(self._artifacts_list_statement("TemplatesApiArtifactsList"))
        # EventBridge publish
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="TemplatesApiPutEvents",
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/{self._props.event_bus_name}"
                ],
            )
        )
        # Start the import and rollback machines, and complete or fail a parked task.
        # **No** `DescribeExecution` and no `GetExecutionHistory`, because no read path
        # may consult Step Functions for job state.
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="TemplatesApiStartExecutions",
                actions=["states:StartExecution", "states:StopExecution"],
                resources=[
                    self._import_state_machine_arn(),
                    self._rollback_state_machine_arn(),
                ],
            )
        )
        # Resuming a parked import. Task-token calls are not scoped to a
        # state-machine ARN by IAM — the token itself is the capability, which is exactly
        # why it is on secret custody terms and lets one module consume it.
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="TemplatesApiResumeParkedTask",
                actions=["states:SendTaskSuccess", "states:SendTaskFailure"],
                resources=["*"],
            )
        )
        # Invoke the shared REST API as a signed service principal, for the same single
        # reason the import and rollback workers have it: the hydration route's supersede
        # observes and deletes a stale hydrated resource through the one seam. Deliberately
        # not `lambda:InvokeFunction` on any destination — a direct invoke bypasses the
        # authorizer, which is what the seam exists to prevent.
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="TemplatesApiInvokeSharedApi",
                actions=["execute-api:Invoke"],
                resources=[f"arn:aws:execute-api:{self.region}:{self.account}:*/*/*/*"],
            )
        )
        return fn

    def _artifacts_list_statement(self, sid: str) -> iam.PolicyStatement:
        """``s3:ListBucket`` on the artifacts bucket, for a role that publishes releases.

        Publishing a release body first checks that its key does not exist yet
        (``HeadObject``, the immutability check). Without ``ListBucket`` S3 answers that
        check for a missing key with 403 rather than 404, so every publish of a new
        release fails. The deploy seeder carries the same grant for the same reason.
        """
        return iam.PolicyStatement(
            sid=sid,
            actions=["s3:ListBucket"],
            resources=[f"arn:aws:s3:::{self._infra_bucket_name}"],
        )

    def _create_publisher_worker(self):
        """Create the Templates Publisher worker Lambda."""
        fn = self._factory.worker_function(
            "TemplatesPublisher",
            entry="backend/src/templates/workers/publisher",
            handler="handler.handler",
            # Short name only — BaseLambda prepends {prefix}-{environment};
            # passing a full name here double-prefixed the deployed function.
            function_name="templates-publisher",
            domain_layer=self._templates_domain_layer,
            layers_extra=[self._opensearch_layer],
            execution_role=self._templates_os_role,
            vpc=True,
            exclude=self._EXCLUDE,
            environment_variables=self._common_env(),
            description="Templates Service publisher — packages and publishes template artifacts",
        )
        # DynamoDB read/write
        self._templates_table.grant_read_write_data(fn.function)
        # S3 get/put/head on templates prefix
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="TemplatesPublisherArtifactsReadWrite",
                actions=["s3:GetObject", "s3:PutObject", "s3:HeadObject"],
                resources=[
                    f"arn:aws:s3:::{self._infra_bucket_name}/{TemplatesService.ARTIFACTS_PREFIX}*"
                ],
            )
        )
        fn.function.add_to_role_policy(
            self._artifacts_list_statement("TemplatesPublisherArtifactsList")
        )
        # EventBridge publish
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="TemplatesPublisherPutEvents",
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/{self._props.event_bus_name}"
                ],
            )
        )
        return fn

    def _create_projector_worker(self):
        """Create the OpenSearch projector Lambda + wire DynamoDB stream source."""
        projector_env = {
            "OPENSEARCH_ENDPOINT": self._opensearch_endpoint,
            "OPENSEARCH_REGION": self.region,
            "TEMPLATES_SEARCH_INDEX": TemplatesService.OPENSEARCH_INDEX,
            # Needed by the on-demand ``{"action": "reproject"}`` rebuild, which
            # scans the catalog rather than replaying the stream.
            "TEMPLATES_TABLE_NAME": self._templates_table.table_name,
        }
        fn = self._factory.worker_function(
            "TemplatesOsProjector",
            entry="backend/src/templates/workers/opensearch_projector",
            handler="handler.handler",
            # Short name only — BaseLambda prepends {prefix}-{environment}.
            function_name="templates-os-projector",
            domain_layer=self._templates_domain_layer,
            layers_extra=[self._opensearch_layer],
            execution_role=self._templates_os_role,
            vpc=True,
            exclude=self._EXCLUDE,
            environment_variables=projector_env,
            description=(
                "Projects template catalog root records to the OpenSearch "
                "ml-templates index; supports on-demand reprojection"
            ),
        )
        # Read access for the on-demand reprojection's table scan. The three
        # templates Lambdas share one imported execution role, so this is the
        # same grant the API already holds — stated here so removing the API's
        # grant cannot silently break the rebuild.
        self._templates_table.grant_read_data(fn.function)
        # DynamoDB Streams source — unfiltered; the handler gates on
        # ``entity_type``.
        #
        # There was an event-source filter on ``Keys.SK == "META"`` here. The
        # tenant re-key made the sort key ``PACKAGE#<id>#META``, so
        # ``META`` is now a *suffix*, and Lambda event filtering has no suffix
        # rule — only prefix, equals, exists and numeric. Filtering on
        # ``NewImage.entity_type`` instead would drop ``REMOVE`` records (which
        # carry only ``OldImage``) unless doubled, and a filter that silently
        # matches nothing leaves the read model quietly stale. The projector's
        # ``entity_type`` gate is authoritative either way, so the filter is
        # dropped: the cost is extra invocations on release/ref/edge/version
        # writes, which happen at publish and deploy time only.
        # A stream mapping with retries and no `on_failure` DROPS the batch once they
        # are exhausted: nothing holds it, nothing alarms, and the records age out of
        # the 24h stream unrecoverably — exactly the "read model quietly stale"
        # outcome the filter note above is careful to avoid, arriving by another
        # route. Enforced by tests/test_stream_dlq_invariant.py.
        projector_observability = self._observability()
        projector_dlq = ManagedDeadLetterQueue(
            self,
            "TemplatesOsProjector",
            ManagedDeadLetterQueueProps(
                name="templates-os-projector",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="templates",
                alarm_topic=projector_observability.alarm_topic,
                escalator_function_arn=projector_observability.escalator_function_arn,
                retention_period=Duration.days(14),
                removal_policy=self._props.removal_policy,
            ),
        ).dlq
        fn.function.add_event_source(
            lambda_events.DynamoEventSource(
                self._templates_table,
                starting_position=lambda_.StartingPosition.TRIM_HORIZON,
                batch_size=25,
                retry_attempts=3,
                bisect_batch_on_error=True,
                report_batch_item_failures=True,
                on_failure=lambda_events.SqsDlq(projector_dlq),
            )
        )
        return fn

    def _observability(self):
        """The stack's observability wiring, created once.

        ``import_observability`` builds a ``PlatformObservabilityWiring`` construct,
        so a second call in the same stack raises "There is already a Construct with
        name 'PlatformObservabilityWiring'". Two consumers now need it (the lineage
        DLQ and the OpenSearch projector's stream DLQ), so it is memoized rather
        than constructed at each call site.
        """
        from constructs.core import import_observability

        if getattr(self, "_observability_memo", None) is None:
            self._observability_memo = import_observability(
                self,
                resource_prefix=self._props.resource_prefix,
                environment=self._props.environment,
            )
        return self._observability_memo

    def _create_import_task_worker(self):
        """The state machine's single task Lambda — plan · create · activate · finalize.

        One Lambda for four phases because they share the job read, the actor
        derivation and the conditional-write discipline; four would be four copies of
        that. It needs the ``BACKGROUND`` profile rather than an API one: a
        destination create is a cross-service HTTPS round trip.
        """
        fn = self._factory.worker_function(
            "TemplatesImportTask",
            entry="backend/src/templates/workers/import_task",
            handler="handler.handler",
            function_name="templates-import-task",
            domain_layer=self._templates_domain_layer,
            layers_extra=[self._opensearch_layer],
            execution_role=self._templates_os_role,
            vpc=True,
            exclude=self._EXCLUDE,
            environment_variables={
                **self._common_env(),
                # The one cross-domain seam: SigV4 HTTPS to the shared API Gateway,
                # including the /v1 stage (destination paths are appended bare).
                EnvVars.PLATFORM_API_BASE_URL: self._api_gateway_endpoint,
            },
            description=(
                "Templates import state machine task — creates planned resources "
                "through the owning domains' public APIs"
            ),
        )
        self._templates_table.grant_read_data(fn.function)
        self._imports_table.grant_read_write_data(fn.function)
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="TemplatesImportTaskArtifactsRead",
                actions=["s3:GetObject", "s3:HeadObject"],
                resources=[
                    f"arn:aws:s3:::{self._infra_bucket_name}/{TemplatesService.ARTIFACTS_PREFIX}*"
                ],
            )
        )
        # The **only** cross-domain grant: invoke the shared REST API as a signed
        # service principal. Deliberately not `lambda:InvokeFunction` on any
        # destination — a direct invoke bypasses the authorizer, which is what the seam
        # exists to prevent, and the grant is the thing that makes it possible.
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="TemplatesImportTaskInvokeSharedApi",
                actions=["execute-api:Invoke"],
                resources=[f"arn:aws:execute-api:{self.region}:{self.account}:*/*/*/*"],
            )
        )
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="TemplatesImportTaskPutEvents",
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/{self._props.event_bus_name}"
                ],
            )
        )
        return fn

    def _create_lineage_events_worker(self):
        """The single liveness owner — destination lifecycle events → lineage.

        A **direct EventBridge target rather than an SQS consumer.** The work is one
        conditional DynamoDB update whose only failure mode is a retry, and the rule
        carries its own retry policy and dead-letter queue. Interposing a queue would
        add a second at-least-once boundary to deduplicate against and would buy
        ordering the handler does not use — it deduplicates on ``event_id`` and its
        effect is idempotent either way.

        The event pattern is **narrow on purpose**: it names the six
        ``(source, detail-type)`` pairs the domain vocabulary declares, so the handler
        is not invoked for the overwhelming majority of bus traffic it would ignore.
        Its own `LIFECYCLE_EVENTS` table remains authoritative — the pattern is a cost
        control, not the contract.
        """
        from aws_cdk import aws_events as events

        fn = self._factory.worker_function(
            "TemplatesLineageEvents",
            entry="backend/src/templates/workers/lineage_events",
            handler="handler.handler",
            function_name="templates-lineage-events",
            domain_layer=self._templates_domain_layer,
            layers_extra=[self._opensearch_layer],
            execution_role=self._templates_os_role,
            vpc=True,
            exclude=self._EXCLUDE,
            environment_variables=self._common_env(),
            description=(
                "Records whether imported resources still exist — the single owner of "
                "resource liveness"
            ),
        )
        self._imports_table.grant_read_write_data(fn.function)

        # A Lambda failure destination is the hardest kind of queue to notice
        # filling up, so the alarm topic and escalator are wired too — without
        # them the queue gets naming and tags but nothing watches its depth,
        # which is the specific problem ManagedDeadLetterQueue exists to solve.
        observability = self._observability()
        dlq = ManagedDeadLetterQueue(
            self,
            "TemplatesLineageEvents",
            ManagedDeadLetterQueueProps(
                name="templates-lineage-events",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="templates",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                retention_period=Duration.days(14),
                removal_policy=self._props.removal_policy,
            ),
        ).queue

        event_bus = events.EventBus.from_event_bus_name(
            self, "LineageEventBus", self._props.event_bus_name
        )
        for index, (source, detail_types) in enumerate(
            TemplatesService.LIFECYCLE_EVENT_SOURCES.items()
        ):
            app_bus_rule(
                self,
                f"TemplatesLineageRule{index}",
                event_bus=event_bus,
                event_pattern=events.EventPattern(
                    source=[source],
                    detail_type=list(detail_types),
                ),
                targets=[
                    AppBusTarget.function(
                        fn.function,
                        retry_attempts=2,
                        dead_letter_queue=dlq,
                    )
                ],
                description=(
                    "Destination lifecycle events that change whether an imported "
                    "resource is still live"
                ),
            )
        return fn

    def _create_deprovision_tenant_worker(self):
        """Erase the templates domain's data on the tenant cascade delete.

        Subscribes to ``media-lake.tenants`` / ``TenantDeletionRequested`` and deletes
        the deleted tenant's partition of the imports table — installations, installed
        resources, jobs, lineage and the control row — then acks ``TenantDataErased``.
        Same durable-delivery shape as the lineage-events worker: a direct EventBridge
        target with retry and a dead-letter queue. The published catalog is not
        touched; see the worker's module docstring.
        """
        from aws_cdk import aws_events as events

        fn = self._factory.worker_function(
            "TemplatesDeprovisionTenant",
            entry="backend/src/templates/workers/deprovision_tenant",
            handler="handler.handler",
            function_name="templates-deprovision-tenant",
            domain_layer=self._templates_domain_layer,
            exclude=self._EXCLUDE,
            environment_variables=self._common_env(),
            description=(
                "Erases a deleted tenant's template installations, jobs and lineage on "
                "TenantDeletionRequested"
            ),
        )
        self._imports_table.grant_read_write_data(fn.function)
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="TemplatesDeprovisionPutEvents",
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/{self._props.event_bus_name}"
                ],
            )
        )

        observability = self._observability()
        dlq = ManagedDeadLetterQueue(
            self,
            "TemplatesDeprovisionTenant",
            ManagedDeadLetterQueueProps(
                name="templates-deprovision-tenant",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="templates",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                retention_period=Duration.days(14),
                removal_policy=self._props.removal_policy,
            ),
        ).queue

        # The target's DLQ above catches only a failure to DELIVER the event. Once Lambda has
        # accepted it, a function error is retried twice by Lambda's async queue and then
        # dropped, which left a deleted tenant half-erased with no trace and no alarm. The
        # on-failure destination sends the exhausted event to the same alarmed queue.
        fn.function.configure_async_invoke(
            on_failure=lambda_destinations.SqsDestination(dlq),
            retry_attempts=2,
        )
        event_bus = events.EventBus.from_event_bus_name(
            self, "DeprovisionEventBus", self._props.event_bus_name
        )
        app_bus_rule(
            self,
            "TenantDeletionRequestedTemplatesRule",
            event_bus=event_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.tenants"],
                detail_type=["TenantDeletionRequested"],
            ),
            targets=[
                AppBusTarget.function(
                    fn.function,
                    retry_attempts=2,
                    dead_letter_queue=dlq,
                )
            ],
            description="Tenant cascade delete: erase the tenant's templates partition",
        )
        return fn

    def _create_rollback_task_worker(self):
        """The rollback machine's task Lambda — plan · delete · finalize.

        A **separate Lambda from the import task**, not a fifth action on it. The two
        per-resource axes have one writing machine each, and "which axis may this
        file write" is the one thing about these two modules that must never be edited by
        accident: nothing here creates, nothing there deletes. Sharing the function would
        make that a code-review property instead of a deployment one.
        """
        fn = self._factory.worker_function(
            "TemplatesRollbackTask",
            entry="backend/src/templates/workers/rollback_task",
            handler="handler.handler",
            function_name="templates-rollback-task",
            domain_layer=self._templates_domain_layer,
            layers_extra=[self._opensearch_layer],
            execution_role=self._templates_os_role,
            vpc=True,
            exclude=self._EXCLUDE,
            environment_variables={
                **self._common_env(),
                EnvVars.PLATFORM_API_BASE_URL: self._api_gateway_endpoint,
            },
            description=(
                "Templates rollback state machine task — removes exactly what one import "
                "created, in reverse dependency order"
            ),
        )
        self._imports_table.grant_read_write_data(fn.function)
        # No catalog read and no artifacts read: a rollback deletes from the job's own
        # record and never needs the source content. The narrower grant is the point.
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="TemplatesRollbackTaskInvokeSharedApi",
                actions=["execute-api:Invoke"],
                resources=[f"arn:aws:execute-api:{self.region}:{self.account}:*/*/*/*"],
            )
        )
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="TemplatesRollbackTaskPutEvents",
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/{self._props.event_bus_name}"
                ],
            )
        )
        return fn

    def _create_rollback_state_machine(self) -> sfn.StateMachine:
        """The rollback machine — plan, then levels in **reverse** dependency order.

        Its own machine rather than a branch of the import one. Two unrelated flows in one
        machine would mean every state carrying a "which direction am I going" flag, two
        retriers and two failure vocabularies stacked on each other, and one definition
        whose blast radius depends on a boolean.

        The reversal itself is *not* here — it is in the plan task, over the job's own
        frozen plan, so the machine iterates whatever levels it is handed and the ordering
        decision stays testable without CloudFormation.
        """
        log_group = logs.LogGroup(
            self,
            "RollbackStateMachineLogGroup",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=self._props.removal_policy,
        )

        task_retry: dict[str, Any] = {
            "errors": [
                "TransientDeleteError",
                "Lambda.ServiceException",
                "Lambda.AWSLambdaException",
                "Lambda.SdkClientException",
                "Lambda.TooManyRequestsException",
            ],
            "interval": Duration.seconds(2),
            "max_attempts": 3,
            "backoff_rate": 2.0,
        }

        plan = tasks.LambdaInvoke(
            self,
            "PlanRollback",
            lambda_function=self._rollback_task.function,
            payload=sfn.TaskInput.from_object(
                {
                    "action": "plan",
                    "job_id": sfn.JsonPath.string_at("$.job_id"),
                    "tenant_id": sfn.JsonPath.string_at("$.tenant_id"),
                }
            ),
            payload_response_only=True,
            result_path="$.plan",
        )
        plan.add_retry(**task_retry)

        delete = tasks.LambdaInvoke(
            self,
            "DeleteResource",
            lambda_function=self._rollback_task.function,
            payload=sfn.TaskInput.from_object(
                {
                    "action": "delete",
                    "job_id": sfn.JsonPath.string_at("$.job_id"),
                    "tenant_id": sfn.JsonPath.string_at("$.tenant_id"),
                    "resource_logical_id": sfn.JsonPath.string_at("$.resource_logical_id"),
                }
            ),
            payload_response_only=True,
        )
        delete.add_retry(**task_retry)
        # A per-resource failure is recorded on the job, never surfaced as a machine
        # failure: the rest of the level must still be attempted so the report can say
        # what happened to every candidate rather than stopping at the first refusal.
        delete.add_catch(
            sfn.Pass(self, "DeleteFailureRecorded"),
            errors=["States.ALL"],
            result_path="$.error",
        )

        delete_level = sfn.Map(
            self,
            "DeleteLevel",
            items_path="$.level",
            max_concurrency=10,
            parameters={
                "job_id": sfn.JsonPath.string_at("$.job_id"),
                "tenant_id": sfn.JsonPath.string_at("$.tenant_id"),
                "resource_logical_id": sfn.JsonPath.string_at("$$.Map.Item.Value"),
            },
            result_path=sfn.JsonPath.DISCARD,
        )
        delete_level.item_processor(delete)

        levels = sfn.Map(
            self,
            "DeleteLevelsInReverseOrder",
            items_path="$.plan.levels",
            # **One.** Levels are sequential in the same sense creation's are: deleting a
            # dependency beside its dependent is the failure the ordering exists to
            # prevent, in the opposite direction.
            max_concurrency=1,
            parameters={
                "job_id": sfn.JsonPath.string_at("$.job_id"),
                "tenant_id": sfn.JsonPath.string_at("$.tenant_id"),
                "level": sfn.JsonPath.object_at("$$.Map.Item.Value"),
            },
            result_path=sfn.JsonPath.DISCARD,
        )
        levels.item_processor(delete_level)

        finalize = tasks.LambdaInvoke(
            self,
            "FinalizeRollback",
            lambda_function=self._rollback_task.function,
            payload=sfn.TaskInput.from_object(
                {
                    "action": "finalize",
                    "job_id": sfn.JsonPath.string_at("$.job_id"),
                    "tenant_id": sfn.JsonPath.string_at("$.tenant_id"),
                }
            ),
            payload_response_only=True,
            result_path="$.final",
        )
        finalize.add_retry(**task_retry)

        return sfn.StateMachine(
            self,
            "RollbackStateMachine",
            state_machine_name=(
                f"{self._props.resource_prefix}-{self._props.environment}-templates-rollback"
            ),
            definition_body=sfn.DefinitionBody.from_chainable(plan.next(levels).next(finalize)),
            state_machine_type=sfn.StateMachineType.STANDARD,
            timeout=Duration.days(1),
            logs=sfn.LogOptions(
                destination=log_group,
                level=sfn.LogLevel.ALL,
                include_execution_data=False,
            ),
            tracing_enabled=True,
            removal_policy=self._props.removal_policy,
        )

    def _create_import_state_machine(self) -> sfn.StateMachine:
        """The import state machine — plan, then levels sequentially.

        Conforms to the existing platform-tier precedent
        (``constructs/compute/pre_deployment_validation.py``): CloudFormation-generated
        log-group name — that construct records why a physical name collides with
        orphaned auto-created Step Functions log groups — ``LogLevel.ALL``, tracing,
        and the stack's removal policy. **No shared construct is extracted**; it is
        explicit that the second domain to need one earns it.

        `include_execution_data=False` is load-bearing, not tidiness: raw state I/O
        can carry variable values, and execution history is not a place secrets should
        accumulate.

        Retriers live on the **inner task**, never on the iterator: a retrier on an
        inline ``Map`` re-runs *all* iterations rather than the failed ones, which
        would re-attempt creations that already succeeded.
        """
        log_group = logs.LogGroup(
            self,
            "ImportStateMachineLogGroup",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=self._props.removal_policy,
        )

        task_retry: dict[str, Any] = {
            "errors": [
                "Lambda.ServiceException",
                "Lambda.AWSLambdaException",
                "Lambda.SdkClientException",
                "Lambda.TooManyRequestsException",
            ],
            "interval": Duration.seconds(2),
            "max_attempts": 3,
            "backoff_rate": 2.0,
        }

        # A destination that is merely COLD needs a longer budget than a Lambda
        # service exception does, so it gets its own retrier.
        #
        # On the FIRST deploy of a fresh account, hydration is the first caller
        # of every downstream service, so it absorbs each one's cold start. The
        # shared budget above is ~14s (2+4+8), and that is not enough: an entity
        # type creation failed with `http_503` — "the type catalog did not
        # answer" — 56 seconds after SchemaServiceStack reached CREATE_COMPLETE.
        # The stack dependency proves the catalog EXISTS; it does not prove the
        # service behind it will answer yet. A re-run 30 minutes later completed
        # the same hydration in 128s with no code change, which is what tells us
        # the condition clears on its own and the classification was right all
        # along — only the budget was wrong.
        #
        # 3+6+12+24+48 = 93s of waiting across 6 attempts. The ceiling is the
        # hydration custom resource's per-entry poll timeout
        # (_JOB_POLL_TIMEOUT_SECONDS = 240s in
        # infra/custom_resources/instantiate_default_pipelines/handler.py): the
        # job must still SETTLE inside that window, and entries are polled
        # sequentially inside one 10-minute Lambda, so buying more retry time by
        # raising the poll timeout would multiply the worst case across every
        # entry. 93s leaves ~147s for the real work of the entry that retried.
        destination_retry: dict[str, Any] = {
            "errors": ["TransientDestinationError"],
            "interval": Duration.seconds(3),
            "max_attempts": 5,
            "backoff_rate": 2.0,
        }

        plan = tasks.LambdaInvoke(
            self,
            "PlanImport",
            lambda_function=self._import_task.function,
            payload=sfn.TaskInput.from_object(
                {
                    "action": "plan",
                    "job_id": sfn.JsonPath.string_at("$.job_id"),
                    "tenant_id": sfn.JsonPath.string_at("$.tenant_id"),
                }
            ),
            # State I/O carries references only — the plan itself stays on the
            # job item, well inside SFN's 256 KiB payload cap.
            payload_response_only=True,
            result_path="$.plan",
        )
        # Ordered: SFN takes the FIRST retrier whose error list matches, so the
        # patient destination budget must be registered ahead of the generic one.
        plan.add_retry(**destination_retry)
        plan.add_retry(**task_retry)

        create = tasks.LambdaInvoke(
            self,
            "CreateResource",
            lambda_function=self._import_task.function,
            payload=sfn.TaskInput.from_object(
                {
                    "action": "create",
                    "job_id": sfn.JsonPath.string_at("$.job_id"),
                    "tenant_id": sfn.JsonPath.string_at("$.tenant_id"),
                    "resource_logical_id": sfn.JsonPath.string_at("$.resource_logical_id"),
                }
            ),
            payload_response_only=True,
        )
        create.add_retry(**destination_retry)
        create.add_retry(**task_retry)
        # A per-resource failure is recorded on the job, never surfaced as a job
        # failure: the level must keep going so the job can report exactly
        # which rows landed.
        create.add_catch(
            sfn.Pass(self, "CreateFailureRecorded"),
            errors=["States.ALL"],
            result_path="$.error",
        )

        create_level = sfn.Map(
            self,
            "CreateLevel",
            items_path="$.level",
            # Inline mode caps at 40 concurrent iterations regardless of this value,
            # and MAX_RESOURCES_PER_PACKAGE is 100 — so a wide level defers rather
            # than failing. Inline is deliberate: it keeps iteration events in the
            # parent history, which is what the 25,000-event budget argument rests on.
            max_concurrency=10,
            parameters={
                "job_id": sfn.JsonPath.string_at("$.job_id"),
                "tenant_id": sfn.JsonPath.string_at("$.tenant_id"),
                "resource_logical_id": sfn.JsonPath.string_at("$$.Map.Item.Value"),
            },
            result_path=sfn.JsonPath.DISCARD,
        )
        create_level.item_processor(create)

        levels = sfn.Map(
            self,
            "CreateLevelsInOrder",
            items_path="$.plan.levels",
            # **One** — levels are sequential by definition. A dependent created
            # beside its dependency is the whole failure topological ordering exists
            # to prevent, so this is not a tunable.
            max_concurrency=1,
            parameters={
                "job_id": sfn.JsonPath.string_at("$.job_id"),
                "tenant_id": sfn.JsonPath.string_at("$.tenant_id"),
                "level": sfn.JsonPath.object_at("$$.Map.Item.Value"),
            },
            result_path=sfn.JsonPath.DISCARD,
        )
        levels.item_processor(create_level)

        activate = tasks.LambdaInvoke(
            self,
            "ActivateResource",
            lambda_function=self._import_task.function,
            payload=sfn.TaskInput.from_object(
                {
                    "action": "activate",
                    "job_id": sfn.JsonPath.string_at("$.job_id"),
                    "tenant_id": sfn.JsonPath.string_at("$.tenant_id"),
                    "resource_logical_id": sfn.JsonPath.string_at("$.resource_logical_id"),
                    # Which phases this execution runs. The activate task narrows what it
                    # will touch on a reactivation: only `created_inactive` rows, never a
                    # row that is already live. Without it a reactivation re-publishes an
                    # already-published schema version, is refused as immutable, and
                    # records a healthy resource as inactive — found on a dev environment.
                    "mode": sfn.JsonPath.string_at("$.mode"),
                }
            ),
            payload_response_only=True,
        )
        activate.add_retry(**destination_retry)
        activate.add_retry(**task_retry)
        activate.add_catch(
            sfn.Pass(self, "ActivationFailureRecorded"),
            errors=["States.ALL"],
            result_path="$.error",
        )

        activate_level = sfn.Map(
            self,
            "ActivateLevel",
            items_path="$.level",
            # Same width as CreateLevel: resources within one level are independent
            # by construction, so activating them together is safe.
            max_concurrency=10,
            parameters={
                "job_id": sfn.JsonPath.string_at("$.job_id"),
                "tenant_id": sfn.JsonPath.string_at("$.tenant_id"),
                "resource_logical_id": sfn.JsonPath.string_at("$$.Map.Item.Value"),
                # Threaded through both Map levels so the task can read it — a Map's
                # item scope is built from `parameters` alone, so anything the inner
                # task needs has to be carried down explicitly.
                "mode": sfn.JsonPath.string_at("$.mode"),
            },
            result_path=sfn.JsonPath.DISCARD,
        )
        activate_level.item_processor(activate)

        activate_all = sfn.Map(
            self,
            "ActivateEverythingCreated",
            # Activation runs after ALL creations, and **in dependency order**
            # — the same nested level shape creation uses, for the same reason.
            #
            # It was a flat parallel Map over every resource, on the argument that
            # creation ordering was sufficient because a resource's dependencies
            # already exist by then. That covers dependencies on *existence*, and
            # misses dependencies on *activation*: activation is where a resource
            # becomes resolvable, and one resource's activation can need another's to
            # have happened. Publishing a prompt resolves its pinned `schemaRef`
            # fail-closed, so a prompt activated beside the schema it pins can lose
            # the race and land `created_inactive` — nondeterministically, on content
            # that is entirely correct.
            #
            # Levels are already the frozen plan's answer to "what must happen first",
            # so activation reuses them rather than inventing a second ordering.
            items_path="$.plan.levels",
            # **One** — levels are sequential by definition, exactly as in
            # CreateLevelsInOrder. Not a tunable.
            max_concurrency=1,
            parameters={
                "job_id": sfn.JsonPath.string_at("$.job_id"),
                "tenant_id": sfn.JsonPath.string_at("$.tenant_id"),
                "level": sfn.JsonPath.object_at("$$.Map.Item.Value"),
                "mode": sfn.JsonPath.string_at("$.mode"),
            },
            result_path=sfn.JsonPath.DISCARD,
        )
        activate_all.item_processor(activate_level)

        finalize = tasks.LambdaInvoke(
            self,
            "FinalizeImport",
            lambda_function=self._import_task.function,
            payload=sfn.TaskInput.from_object(
                {
                    "action": "finalize",
                    "job_id": sfn.JsonPath.string_at("$.job_id"),
                    "tenant_id": sfn.JsonPath.string_at("$.tenant_id"),
                }
            ),
            payload_response_only=True,
            result_path="$.final",
        )
        finalize.add_retry(**destination_retry)
        finalize.add_retry(**task_retry)

        # The park **waits**, it does not end. A `Succeed` here would make
        # every resume a second job: the plan, the variables and the creation order the
        # user agreed to would all have to be re-derived, and a second job is the one
        # thing this design exists to avoid.
        await_bindings = tasks.LambdaInvoke(
            self,
            "AwaitBindings",
            lambda_function=self._import_task.function,
            integration_pattern=sfn.IntegrationPattern.WAIT_FOR_TASK_TOKEN,
            payload=sfn.TaskInput.from_object(
                {
                    "action": "park",
                    "job_id": sfn.JsonPath.string_at("$.job_id"),
                    "tenant_id": sfn.JsonPath.string_at("$.tenant_id"),
                    # The credential. The task's only job is to persist it on the job
                    # item so the bindings route can hand it back — it is never returned,
                    # never logged, and consumable from exactly one module.
                    "task_token": sfn.JsonPath.task_token,
                }
            ),
            # Discarded: the job item is the authority for what was supplied, and letting
            # the callback's payload into the state would put user-chosen integration
            # references into execution history.
            result_path=sfn.JsonPath.DISCARD,
            # An explicit deadline well inside the 30-day execution ceiling. Without one
            # a park would wait as long as the execution can, which is a year — long
            # enough for the concurrency slot it holds to look like a leak rather than a
            # wait.
            task_timeout=sfn.Timeout.duration(Duration.days(7)),
            # **No retrier**, and this flag is the whole of it. `LambdaInvoke` adds a
            # six-attempt service-exception retrier *by default*, which on a callback task
            # is actively harmful: a retried attempt is issued a **fresh** token, so the
            # one the job item holds would no longer be the one the machine waits on. The
            # user's resume would then be refused as expired against a park that is still
            # open — with nothing anywhere to point at the cause. An infra test asserts
            # the absence, because the default is silent.
            retry_on_service_exceptions=False,
        )
        await_bindings.add_catch(
            tasks.LambdaInvoke(
                self,
                "ParkExpired",
                lambda_function=self._import_task.function,
                payload=sfn.TaskInput.from_object(
                    {
                        "action": "park_expired",
                        "job_id": sfn.JsonPath.string_at("$.job_id"),
                        "tenant_id": sfn.JsonPath.string_at("$.tenant_id"),
                    }
                ),
                payload_response_only=True,
                result_path="$.expired",
            ),
            errors=["States.Timeout", "States.TaskFailed"],
            result_path="$.park_error",
        )

        # -- self-hosted models --------------------------------------------------
        # Asked for right after the plan, before anything is created, so a model
        # installs while the levels run. A resource that needs a model still being
        # installed is created and held off; after activation the machine checks every
        # CHECK_INTERVAL_SECONDS until no model is waiting (the task ends the wait at
        # WAIT_LIMIT_SECONDS), then a second pass in `models` mode runs only the rows
        # held back: deferred upgrades first, then the held-back activations. A job
        # whose plan needs no model skips the loop and the second pass.
        def models_task(construct_id: str, action: str) -> tasks.LambdaInvoke:
            return tasks.LambdaInvoke(
                self,
                construct_id,
                lambda_function=self._import_task.function,
                payload=sfn.TaskInput.from_object(
                    {
                        "action": action,
                        "job_id": sfn.JsonPath.string_at("$.job_id"),
                        "tenant_id": sfn.JsonPath.string_at("$.tenant_id"),
                    }
                ),
                payload_response_only=True,
                result_path="$.models",
            )

        ensure_models = models_task("EnsureModels", "ensure_models")
        ensure_models.add_retry(**destination_retry)
        ensure_models.add_retry(**task_retry)
        ensure_models_failed = models_task("EnsureModelsFailed", "ensure_models_failed")
        ensure_models_failed.add_retry(**task_retry)
        ensure_models.add_catch(
            ensure_models_failed,
            errors=["TransientDestinationError"],
            result_path="$.models_error",
        )
        check_models = models_task("CheckModels", "check_models")
        check_models.add_retry(**task_retry)

        def second_pass_map(construct_id: str, action: str) -> sfn.Map:
            task = tasks.LambdaInvoke(
                self,
                f"{construct_id}Resource",
                lambda_function=self._import_task.function,
                payload=sfn.TaskInput.from_object(
                    {
                        "action": action,
                        "job_id": sfn.JsonPath.string_at("$.job_id"),
                        "tenant_id": sfn.JsonPath.string_at("$.tenant_id"),
                        "resource_logical_id": sfn.JsonPath.string_at("$.resource_logical_id"),
                        "mode": MODELS_PASS_MODE,
                    }
                ),
                payload_response_only=True,
            )
            task.add_retry(**destination_retry)
            task.add_retry(**task_retry)
            task.add_catch(
                sfn.Pass(self, f"{construct_id}FailureRecorded"),
                errors=["States.ALL"],
                result_path="$.error",
            )
            level = sfn.Map(
                self,
                f"{construct_id}Level",
                items_path="$.level",
                max_concurrency=10,
                parameters={
                    "job_id": sfn.JsonPath.string_at("$.job_id"),
                    "tenant_id": sfn.JsonPath.string_at("$.tenant_id"),
                    "resource_logical_id": sfn.JsonPath.string_at("$$.Map.Item.Value"),
                },
                result_path=sfn.JsonPath.DISCARD,
            )
            level.item_processor(task)
            levels_map = sfn.Map(
                self,
                f"{construct_id}LevelsInOrder",
                items_path="$.plan.levels",
                max_concurrency=1,
                parameters={
                    "job_id": sfn.JsonPath.string_at("$.job_id"),
                    "tenant_id": sfn.JsonPath.string_at("$.tenant_id"),
                    "level": sfn.JsonPath.object_at("$$.Map.Item.Value"),
                },
                result_path=sfn.JsonPath.DISCARD,
            )
            levels_map.item_processor(level)
            return levels_map

        deferred_updates = second_pass_map("CreateDeferred", "create")
        held_activations = second_pass_map("ActivateHeldBack", "activate")
        deferred_updates.next(held_activations).next(finalize)

        wait_for_models = sfn.Wait(
            self,
            "WaitForModels",
            time=sfn.WaitTime.duration(Duration.seconds(MODEL_CHECK_INTERVAL_SECONDS)),
        )
        still_waiting = (
            sfn.Choice(self, "ModelsStillWaiting")
            .when(sfn.Condition.boolean_equals("$.models.waiting", True), wait_for_models)
            .otherwise(deferred_updates)
        )
        wait_for_models.next(check_models)
        check_models.next(still_waiting)
        after_activation = (
            sfn.Choice(self, "PlanNeedsModels")
            .when(sfn.Condition.boolean_equals("$.models.has_models", True), check_models)
            .otherwise(finalize)
        )

        definition = plan.next(ensure_models)
        route = (
            sfn.Choice(self, "ReactivateOrImport")
            .when(
                # An **activation-only** run: reactivation re-attempts activation of
                # resources this job already created and could not make live, so it must
                # not enter the creation levels at all. Relying on the create task's
                # already-created short-circuit would be nearly right and wrong where it
                # matters — that short-circuit only covers rows that *landed*, so a
                # reactivation of a `partial_failed` job would re-attempt its failed rows
                # and become a retry nobody asked for.
                #
                # `is_present` first: an execution started before this branch existed
                # carries no `mode`, and a bare string comparison against a missing path
                # fails the whole state rather than falling through to the default.
                sfn.Condition.and_(
                    sfn.Condition.is_present("$.mode"),
                    sfn.Condition.string_equals("$.mode", "reactivate"),
                ),
                # Straight to activation, which still walks the frozen plan's levels in
                # order — one resource's activation can depend on another's.
                activate_all,
            )
            .otherwise(
                sfn.Choice(self, "ParkedOrProceed")
                .when(
                    sfn.Condition.boolean_equals("$.plan.parked", True),
                    # Resumes into the very same creation states, which is what "carries
                    # on from where it stopped" means. The parked branch of the plan task
                    # returns the same `$.plan` keys as the running branch for exactly
                    # this reason.
                    await_bindings.next(levels),
                )
                .otherwise(levels)
            )
        )
        ensure_models.next(route)
        ensure_models_failed.next(route)
        levels.next(activate_all).next(after_activation)

        return sfn.StateMachine(
            self,
            "ImportStateMachine",
            state_machine_name=(
                f"{self._props.resource_prefix}-{self._props.environment}-templates-import"
            ),
            definition_body=sfn.DefinitionBody.from_chainable(definition),
            state_machine_type=sfn.StateMachineType.STANDARD,
            # Well inside the one-year execution ceiling. An explicit value matters
            # because the default is effectively unbounded and a park that outlives
            # the execution leaves the job holding a dead callback token.
            timeout=Duration.days(30),
            logs=sfn.LogOptions(
                destination=log_group,
                level=sfn.LogLevel.ALL,
                # Raw state I/O may carry variable values.
                include_execution_data=False,
            ),
            tracing_enabled=True,
            removal_policy=self._props.removal_policy,
        )

    # -----------------------------------------------------------------
    # SSM exports + outputs
    # -----------------------------------------------------------------

    def _create_ssm_exports(self) -> None:
        """Publish resource ARNs to SSM for cross-stack references."""
        props = self._props

        ssm.StringParameter(
            self,
            "ApiLambdaArnParam",
            parameter_name=TemplatesService.SSMPaths.api_lambda_arn(
                props.resource_prefix, props.environment
            ),
            string_value=self._api_lambda.function.function_arn,
            description="Templates Service API Lambda ARN",
        )
        ssm.StringParameter(
            self,
            "ImportsTableNameParam",
            parameter_name=TemplatesService.SSMPaths.imports_table_name(
                props.resource_prefix, props.environment
            ),
            string_value=self._imports_table.table_name,
            description="Templates Service import-jobs table name",
        )
        ssm.StringParameter(
            self,
            "ImportsTableArnParam",
            parameter_name=TemplatesService.SSMPaths.imports_table_arn(
                props.resource_prefix, props.environment
            ),
            string_value=self._imports_table.table_arn,
            description="Templates Service import-jobs table ARN",
        )
        ssm.StringParameter(
            self,
            "PublisherLambdaArnParam",
            parameter_name=TemplatesService.SSMPaths.publisher_lambda_arn(
                props.resource_prefix, props.environment
            ),
            string_value=self._publisher.function.function_arn,
            description="Templates Service publisher worker Lambda ARN",
        )
        # Publish the shared artifacts bucket name under the templates SSM namespace
        # so consumers can resolve it without a direct stack dependency.
        ssm.StringParameter(
            self,
            "ArtifactsBucketNameParam",
            parameter_name=TemplatesService.SSMPaths.artifacts_bucket_name(
                props.resource_prefix, props.environment
            ),
            string_value=self._infra_bucket_name,
            description="Shared infrastructure bucket name used by the Templates Service",
        )

    def _create_outputs(self) -> None:
        CfnOutput(
            self,
            "TemplatesApiFunctionArn",
            value=self._api_lambda.function.function_arn,
        )
        CfnOutput(
            self,
            "TemplatesTableName",
            value=self._templates_table.table_name,
        )
        CfnOutput(
            self,
            "TemplateImportsTableName",
            value=self._imports_table.table_name,
        )
