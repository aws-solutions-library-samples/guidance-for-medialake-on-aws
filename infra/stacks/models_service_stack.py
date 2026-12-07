"""CDK stack for the Models Service.

Deploys:
- ModelCatalog DynamoDB table (PK/SK, DynamoDB Streams NEW_AND_OLD_IMAGES, no GSI)
- ModelInvocations DynamoDB table (PK/SK + sparse SweepIndex, TTL)
- ModelsService construct (Lambdas, SQS, EventBridge schedule, API Gateway)
- API Gateway deployment trigger

Follows the same pattern as ConfigServiceStack and ConnectorServiceStack
for authorizer creation and API Gateway deployment.

"""

from dataclasses import dataclass

from aws_cdk import RemovalPolicy, Stack
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_ssm as ssm

from constants import ColdTier, SSMPaths
from constants import DynamoDB as DDBConst
from constructs._cdk import Construct
from constructs.data.cold_tier_provisioner import ColdTierProvisioner
from constructs.data.cold_tier_table import ColdTierTable, ColdTierTableProps
from constructs.data.tables import DynamoDBTable, DynamoDBTableProps, GSIConfig, ProjectionType
from constructs.edge.rest_api import BaseApiGateway


@dataclass
class ModelsServiceStackProps:
    """Properties for ModelsServiceStack."""

    environment: str
    resource_prefix: str
    event_bus_name: str = ""
    log_retention: logs.RetentionDays | None = None
    deploy_api: bool = True
    #: Pipeline/media bucket the inline media-embedding path reads frames from and
    #: writes spilled embedding manifests to.
    pipeline_bucket: object | None = None
    derived_bucket: object | None = None
    #: Optional KMS key encrypting Integration Service credential secrets. This
    #: service reads those secrets to resolve provider credentials, so it needs
    #: kms:Decrypt on the key when one is configured.
    integrations_cmk_arn: str = ""
    #: S3 Tables storage class for the invocations cold export. Intelligent-Tiering
    #: tiers files Frequent → Infrequent (30 days unaccessed) → Archive Instant
    #: Access (90 days), all at millisecond latency with no retrieval fees.
    #: IMMUTABLE once the table exists.
    cold_storage_class: str = "INTELLIGENT_TIERING"
    #: Partition granularity for the cold export and the unit retention deletes in.
    cold_partition_granularity: str = "day"
    #: Days of cold invocation history to keep. ``0`` means never expire, matching
    #: the platform default: history is an audit trail, and a retention job that
    #: silently began deleting it because nobody set a value would be the wrong
    #: default to inherit.
    cold_retention_days: int = 0
    #: Intake bucket a save copies generated media into. Resolved from the SSM
    #: parameter the UploadsBucket construct publishes, so ModelsService does not
    #: take a cross-stack dependency on DataPlaneStack for a bucket NAME.
    uploads_bucket_name: str = ""
    #: CMK encrypting the intake bucket; resolved from SSM alongside its name.
    uploads_bucket_kms_key_arn: str = ""
    #: Days a generated artifact survives. Sourced from
    #: ``infrastructure.s3.working_artifact_expiration_days``.
    working_artifact_expiration_days: int | None = None
    #: ARN of the core CMK the pipeline bucket is encrypted with. Resolved from SSM here
    #: when not supplied, matching how the bucket itself is imported.
    pipeline_cmk_arn: str = ""


class ModelsServiceStack(Stack):
    """Stack for the AI Model Service.

    Creates DynamoDB tables for the model catalog and invocations,
    instantiates the ModelsService construct for Lambdas and integrations,
    and triggers an API Gateway deployment.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: ModelsServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self._props = props
        # ── DynamoDB: ModelCatalog ────────────────────────────────────
        # Single-table design: PK/SK, Streams NEW_AND_OLD_IMAGES, no GSI
        self._catalog_table = DynamoDBTable(
            self,
            "ModelCatalogTable",
            props=DynamoDBTableProps(
                table_name=DDBConst.MODELS_CATALOG_TABLE,
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                enable_streams=True,
                stream_view_type=dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )

        # ── DynamoDB: ModelInvocations ─────────────────────────────────
        # PK/SK + SweepIndex + TTL on "ttl".
        #
        # SweepIndex is SPARSE: only unfinished jobs carry
        # SWEEP_PK (NONTERMINAL#{shard}) and SWEEP_SK ({deadlineAt}#{jobId}); the
        # terminal-status write removes both. The stale-job sweeper Queries each
        # shard for `SWEEP_SK < now`, so it never reads finished jobs, invocation
        # rows or not-yet-due jobs. INCLUDE projects only what the sweeper reads
        # (keep in sync with SWEEP_PROJECTED_ATTRIBUTES in
        # backend/src/models/infra/invocation-repository.ts). It replaces GSI1,
        # whose only reader was the sweeper's Scan.
        self._invocations_table = DynamoDBTable(
            self,
            "ModelInvocationsTable",
            props=DynamoDBTableProps(
                table_name=DDBConst.MODELS_INVOCATIONS_TABLE,
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                global_secondary_indexes=[
                    GSIConfig(
                        index_name="SweepIndex",
                        partition_key_name="SWEEP_PK",
                        sort_key_name="SWEEP_SK",
                        projection_type=ProjectionType.INCLUDE,
                        non_key_attributes=[
                            "tenantId",
                            "jobId",
                            "status",
                            "deadlineAt",
                            "leaseUntil",
                            "invocationType",
                            "logicalModelId",
                            "provider",
                            "providerModelId",
                            "aliasId",
                            "routeIndex",
                        ],
                    ),
                ],
                # Streams, because the observability tiers are fed FROM this table: the
                # projector writes the conformed fact to the cold export and the indexer
                # writes the searchable projection, both as second consumers of this
                # stream. Without it the stack fails at synth-to-deploy with
                # "Attribute 'StreamArn' does not exist" — the event source has nothing to
                # attach to, and the message names neither the table nor the consumer.
                #
                # NEW_AND_OLD_IMAGES to match the catalog table beside it. The consumers
                # only read NewImage, but a uniform view type across the domain means a
                # future consumer that needs the old image does not require a table
                # change — which on DynamoDB is a stream reset, losing whatever had not
                # been consumed.
                enable_streams=True,
                stream_view_type=dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
                time_to_live_attribute="ttl",
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )

        if not props.deploy_api:
            return

        # ── Import shared REST API from SSM ────────────────────────────
        self._rest_api = BaseApiGateway.import_rest_api(
            self,
            "SharedApi",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            deploy_time=True,
        )

        # ── Shared authorizer ID from SSM ──────────────────────────────
        self._authorizer_id = self._create_authorizer()

        # ── Pipeline data bucket for the inline media-embedding path ───
        # Imported from SSM rather than taken as a cross-stack reference. Passing
        # `DataPlaneStack.pipeline_data_bucket.bucket` in directly works on a full
        # deploy but creates a CloudFormation export/import edge, and this stack is
        # routinely deployed with `--exclusively` — which failed with "No export named
        # ml2-uat-DataPlaneStack:ExportsOutputRefPipelineDataBucket... found" because
        # the producing stack had not been updated to publish it. The repo already
        # imports this same bucket by SSM name in `PipelineNodeBuildStack`.
        # The derived bucket holds the filmstrip frames the Decider scores; /decide checks
        # every image reference against `s3://{derived}/tenant/{id}/`. Imported by name,
        # like the pipeline bucket, so this stack stays deployable on its own.
        derived_bucket = props.derived_bucket
        if derived_bucket is None:
            derived_bucket = s3.Bucket.from_bucket_name(
                self,
                "DerivedBucket",
                ssm.StringParameter.value_for_string_parameter(
                    self,
                    SSMPaths.derived_bucket_name(props.resource_prefix, props.environment),
                ),
            )

        # Always: embedding and decision models are runtime models, installed after deploy.
        pipeline_bucket = props.pipeline_bucket
        if pipeline_bucket is None:
            pipeline_bucket = s3.Bucket.from_bucket_name(
                self,
                "PipelineDataBucket",
                ssm.StringParameter.value_for_string_parameter(
                    self,
                    SSMPaths.pipeline_data_bucket_name(props.resource_prefix, props.environment),
                ),
            )

        # ── Cold tier for invocation history ──────────────────────────
        # The provisioner owns the Iceberg table; its service token is resolved
        # from SSM rather than taken as a CloudFormation export, matching the
        # agents and pipelines exports.
        cold_table_bucket_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            ColdTier.SSMPaths.table_bucket_arn(props.resource_prefix, props.environment),
        )
        cold_provisioner_token = ColdTierProvisioner.from_ssm_lookup(
            self,
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )
        self._invocations_cold_tier = ColdTierTable(
            self,
            "InvocationsColdTier",
            props=ColdTierTableProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="models",
                purpose="invocations",
                table_name=ColdTier.MODELS_INVOCATIONS_TABLE,
                # Schema read from the domain's own cold_mappings module — the same
                # module the archiver imports, so the table CDK creates and the
                # columns the archiver writes cannot drift.
                column_types=ColdTier.MODELS_INVOCATIONS_COLUMN_TYPES,
                key_columns=ColdTier.MODELS_INVOCATIONS_KEY_COLUMNS,
                table_bucket_arn=cold_table_bucket_arn,
                provisioner_service_token=cold_provisioner_token,
                # Intelligent-Tiering must be chosen at CREATE — there is no
                # PutTableStorageClass, so a table created STANDARD can only change
                # by being recreated.
                storage_class=props.cold_storage_class,
                partition_granularity=props.cold_partition_granularity,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )

        # The bucket's NAME, resolved in every deployment and separately from the import
        # above. AudioShake stages its inputs and streams its outputs under
        # `audio-models/audioshake/` on this bucket. An operator onboards it at
        # runtime, so every deployment needs the name.
        pipeline_bucket_name = (
            pipeline_bucket.bucket_name
            if pipeline_bucket is not None
            else ssm.StringParameter.value_for_string_parameter(
                self,
                SSMPaths.pipeline_data_bucket_name(props.resource_prefix, props.environment),
            )
        )

        # The CMK guarding that bucket, resolved the same way and for the same reason:
        # a role granted s3:PutObject on a CMK-encrypted bucket is still refused unless
        # it can also mint a data key. Resolved here rather than in the construct so the
        # construct takes a plain ARN, matching integrations_cmk_arn.
        #
        # Resolved in every deployment: the runtime-model I/O path (API and worker) and
        # the AudioShake I/O path (worker) write this bucket in every deployment, so
        # there is no configuration without a consumer.
        core_kms_key_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.core_kms_key_arn(props.resource_prefix, props.environment),
        )
        pipeline_cmk_arn = props.pipeline_cmk_arn or core_kms_key_arn

        # ── ModelsService construct ────────────────────────────────────
        # creates this construct at infra/constructs/domain/models_service.py
        from constructs.domain.models_service import ModelsService, ModelsServiceProps

        self._models_service = ModelsService(
            self,
            "ModelsService",
            props=ModelsServiceProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
                catalog_table=self._catalog_table,
                invocations_table=self._invocations_table,
                rest_api=self._rest_api,
                authorizer_id=self._authorizer_id,
                log_retention=props.log_retention,
                pipeline_bucket=pipeline_bucket,
                derived_bucket=derived_bucket,
                # The models-runtime table is encrypted with the core key (ModelRuntimeStack);
                # its readers decrypt through DynamoDB. The table NAME is computed in the
                # construct, never read from SSM: ModelRuntimeStack depends on this stack.
                core_kms_key_arn=core_kms_key_arn,
                integrations_cmk_arn=props.integrations_cmk_arn,
                invocations_cold_tier=self._invocations_cold_tier,
                cold_retention_days=props.cold_retention_days,
                cold_partition_granularity=props.cold_partition_granularity,
                working_artifact_expiration_days=props.working_artifact_expiration_days,
                # Resolved here rather than passed in: a bucket NAME does not
                # justify a cross-stack dependency on DataPlaneStack, and the
                # deploy-time SSM reference keeps the two independently deployable.
                uploads_bucket_name=(
                    props.uploads_bucket_name
                    or ssm.StringParameter.value_for_string_parameter(
                        self, f"/{props.resource_prefix}/{props.environment}/uploads/bucket-name"
                    )
                ),
                uploads_bucket_kms_key_arn=(
                    props.uploads_bucket_kms_key_arn
                    or ssm.StringParameter.value_for_string_parameter(
                        self, SSMPaths.core_kms_key_arn(props.resource_prefix, props.environment)
                    )
                ),
                pipeline_cmk_arn=pipeline_cmk_arn,
                pipeline_bucket_name=pipeline_bucket_name,
            ),
        )

        # ── /models resource id, for ModelRuntimeStack ─────────────────
        # ModelRuntimeStack mounts the Python `modelctl-api` at /models/runtime
        # (runtime-models-huggingface correction 148). API Gateway refuses a second
        # `/models` sibling, so that stack attaches under THIS resource by id rather
        # than creating its own. Published here; nothing in this stack reads it, so
        # this stack takes no dependency on the runtime stack.
        models_root = self._models_service.api_fn.root_resource
        if models_root is not None:
            ssm.StringParameter(
                self,
                "ModelsApiResourceId",
                parameter_name=SSMPaths.models_api_resource_id(
                    props.resource_prefix, props.environment
                ),
                string_value=models_root.resource_id,
                description="Id of the shared API's /models resource (parent of /models/runtime)",
            )

        # Calling them: every location's gateway, in any region or account; each
        # gateway's own resource policy admits this exact role and nothing else.
        self._models_service.async_worker_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="InvokeLocationGateways",
                actions=["lambda:InvokeFunction"],
                resources=[
                    f"arn:aws:lambda:*:*:function:{props.resource_prefix}-"
                    f"{props.environment}-modelctl-gateway"
                ],
            )
        )
        # The exact principal runtime-model location gateways admit (F9 = A).
        ssm.StringParameter(
            self,
            "ModelsGatewayInvokerRoleArn",
            parameter_name=SSMPaths.models_gateway_invoker_role_arn(
                props.resource_prefix, props.environment
            ),
            string_value=self._models_service.async_worker_fn.function.role.role_arn,
            description="Role that invokes runtime-model location gateways (F9 = A)",
        )

        # ── API Gateway deployment trigger ─────────────────────────────
        self._create_api_deployment()

    # ── Private helpers ────────────────────────────────────────────────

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

    def _create_api_deployment(self) -> None:
        """Trigger an API Gateway deployment with retry + jitter."""
        from constructs.edge.api_deployment import ApiDeploymentTrigger

        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
            stack_label="ModelsServiceStack",
            depends_on=[self._models_service],
        )

    # ── Properties ─────────────────────────────────────────────────────

    @property
    def catalog_table(self) -> dynamodb.ITable:
        """Returns the ModelCatalog DynamoDB table."""
        return self._catalog_table.table

    @property
    def invocations_table(self) -> dynamodb.ITable:
        """Returns the ModelInvocations DynamoDB table."""
        return self._invocations_table.table
