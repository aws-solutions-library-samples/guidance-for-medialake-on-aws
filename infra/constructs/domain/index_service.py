"""Index Service domain construct.

Creates the Index Service API Lambda, 3 worker Lambdas, EventBridge rules,
bootstrap custom resource, and all IAM permissions.

Cross-stack table references use deterministic ResourceNames.table_name().
Non-table SSM references (API Gateway, authorizer, OpenSearch, VPC, layers)
use SSM Parameter Store.

Uses per-domain Lambda layer (domain-indexes) for shared domain/infra code
and opensearch-py dependency. Handler-only ZIPs contain api/ or workers/{name}/
code; domain/ and infra/ are excluded and served from the layer at /opt/python/.

"""

import json
from dataclasses import dataclass
from pathlib import Path

import aws_cdk as cdk
from aws_cdk import CustomResource, Duration, RemovalPolicy
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs

from constants import CloudWatch, ResourceNames
from constants import ContentIndex as ContentIndexConst
from constants import Lambda as LambdaConst
from constants import Vectors as VectorsConst
from constructs._cdk import Construct
from constructs.compute import LambdaFactory
from constructs.compute.api_lambda import ApiLambdaConstruct
from constructs.compute.base_lambda import LambdaProfiles
from constructs.compute.custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)
from constructs.core import ObservabilityWiring
from constructs.data.app_bus import AppBusTarget, app_bus_rule
from constructs.domain.content_index_reconcile import (
    ContentIndexReconcile,
    ContentIndexReconcileProps,
)


@dataclass
class IndexServiceProps:
    """Properties for IndexService construct.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        resource_prefix: Resource prefix for naming (e.g., "mlake")
        config_table_name: Config DynamoDB table name
        opensearch_endpoint: OpenSearch domain endpoint
        s3_vector_bucket_name: S3 Vector Bucket name
        s3_vector_bucket_arn: S3 Vector Bucket ARN
        rest_api: Imported API Gateway REST API
        authorizer_id: API Gateway authorizer ID
        factory: LambdaFactory for creating Lambdas
        indexes_domain_layer: Per-domain Lambda layer (domain-indexes) with opensearch-py.
        event_bus: EventBridge bus for rules
        removal_policy: Removal policy for resources
    """

    environment: str
    resource_prefix: str
    config_table_name: str
    opensearch_endpoint: str
    s3_vector_bucket_name: str
    s3_vector_bucket_arn: str
    rest_api: object
    authorizer_id: str
    factory: LambdaFactory
    indexes_domain_layer: lambda_.ILayerVersion
    opensearch_layer: lambda_.ILayerVersion
    opensearch_role: iam.IRole
    event_bus: events.IEventBus
    reconcile_role: iam.IRole
    observability: ObservabilityWiring
    api_gateway_endpoint: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class IndexService(Construct):
    """Index Service — API Lambda, workers, EventBridge rules, bootstrap CR."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: IndexServiceProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props

        self._create_api_lambda()
        self._create_worker_lambdas()
        self._create_eventbridge_rules()
        self._grant_iam_permissions()
        self._create_bootstrap_custom_resource()
        self._create_content_index_planes()

    # ------------------------------------------------------------------
    # API Lambda
    # ------------------------------------------------------------------

    def _create_api_lambda(self) -> None:
        """Create the Index Service API Lambda at /indexes.

        Uses domain-indexes layer (includes opensearch-py) for shared domain/infra code.

        The function keeps its own least-privilege execution role and **assumes**
        the shared search FGAC role for OpenSearch access (``OPENSEARCH_ROLE_ARN``),
        rather than running as that role. It needs OpenSearch write access because
        ``POST /indexes/search-indexes/{id}/vectors`` writes embeddings into KNN
        indexes, and fine-grained access control authorizes on the caller's role
        being mapped into a category — so ambient credentials from a private role
        would be unmapped and every KNN write would 403.

        Adopting the category role as the execution role would also work and would
        be the smaller diff, but it would hand this function every permission the
        three index workers hold on that shared role (and vice versa). Assuming it
        keeps the health-probe and config-table grants on a role only this
        function holds.

        """
        self._api_fn = self._props.factory.api_function(
            "IndexesApi",
            entry="backend/src/indexes/api",
            handler="handler.handler",
            resource_path="indexes",
            rest_api=self._props.rest_api,
            authorizer_id=self._props.authorizer_id,
            description="Index Service API — search index CRUD and vector ingestion",
            domain_layer=self._props.indexes_domain_layer,
            layers_extra=[self._props.opensearch_layer],
            vpc=True,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                "CONFIG_TABLE_NAME": self._props.config_table_name,
                "OPENSEARCH_ENDPOINT": self._props.opensearch_endpoint,
                "OPENSEARCH_REGION": cdk.Stack.of(self).region,
                # Assume the FGAC-mapped category role for OpenSearch calls; the
                # opensearch-client layer picks this up and signs with it.
                "OPENSEARCH_ROLE_ARN": self._props.opensearch_role.role_arn,
                "S3_VECTOR_BUCKET_NAME": self._props.s3_vector_bucket_name,
            },
            provisioned_concurrent_executions=0,
        )

    # ------------------------------------------------------------------
    # Worker Lambdas
    # ------------------------------------------------------------------

    def _create_worker_lambdas(self) -> None:
        """Create 3 worker Lambdas for async index operations.

        Workers use ``worker_function(vpc=True)`` because they connect to the
        VPC-internal OpenSearch domain. Uses domain-indexes layer (includes
        opensearch-py) for shared domain/infra code.
        """
        stack = cdk.Stack.of(self)
        common_env = {
            "CONFIG_TABLE_NAME": self._props.config_table_name,
            "OPENSEARCH_ENDPOINT": self._props.opensearch_endpoint,
            "OPENSEARCH_REGION": stack.region,
            "S3_VECTOR_BUCKET_NAME": self._props.s3_vector_bucket_name,
        }
        common_exclude = ["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"]

        self._create_worker = self._props.factory.worker_function(
            "CreateSearchIndexWorker",
            function_name="create-search-index",
            entry="backend/src/indexes/workers/create_search_index",
            domain_layer=self._props.indexes_domain_layer,
            layers_extra=[self._props.opensearch_layer],
            vpc=True,
            description="Creates physical OpenSearch or S3 Vector indexes",
            environment_variables=common_env,
            profile=LambdaProfiles.BACKGROUND,
            execution_role=self._props.opensearch_role,
            exclude=common_exclude,
        )

        self._delete_worker = self._props.factory.worker_function(
            "DeleteSearchIndexWorker",
            function_name="delete-search-index",
            entry="backend/src/indexes/workers/delete_search_index",
            domain_layer=self._props.indexes_domain_layer,
            layers_extra=[self._props.opensearch_layer],
            vpc=True,
            description="Deletes physical OpenSearch or S3 Vector indexes",
            environment_variables=common_env,
            profile=LambdaProfiles.BACKGROUND,
            execution_role=self._props.opensearch_role,
            exclude=common_exclude,
        )

    # ------------------------------------------------------------------
    # EventBridge Rules
    # ------------------------------------------------------------------

    def _create_eventbridge_rules(self) -> None:
        """Create the EventBridge rules routing index lifecycle events to workers."""
        props = self._props
        prefix = f"{props.resource_prefix}-{props.environment}"

        create_rule = app_bus_rule(
            self,
            "CreateIndexRule",
            rule_name=f"{prefix}-index-create-requested",
            event_bus=props.event_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.indexes"],
                detail_type=["SearchIndexCreateRequested"],
            ),
            description="Routes SearchIndexCreateRequested → create-search-index worker",
        )
        create_rule.add_target(
            AppBusTarget.function(self._create_worker.function, retry_attempts=2)
        )

        delete_rule = app_bus_rule(
            self,
            "DeleteIndexRule",
            rule_name=f"{prefix}-index-delete-requested",
            event_bus=props.event_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.indexes"],
                detail_type=["SearchIndexDeleteRequested"],
            ),
            description="Routes SearchIndexDeleteRequested → delete-search-index worker",
        )
        delete_rule.add_target(
            AppBusTarget.function(self._delete_worker.function, retry_attempts=2)
        )

    # ------------------------------------------------------------------
    # IAM Permissions
    # ------------------------------------------------------------------

    def _grant_iam_permissions(self) -> None:
        """Grant IAM permissions following least-privilege principle."""
        stack = cdk.Stack.of(self)
        config_table_arn = (
            f"arn:aws:dynamodb:{stack.region}:{stack.account}:table/{self._props.config_table_name}"
        )
        config_table_resources = [config_table_arn, f"{config_table_arn}/index/*"]

        config_policy = iam.PolicyStatement(
            actions=[
                "dynamodb:GetItem",
                "dynamodb:PutItem",
                "dynamodb:UpdateItem",
                "dynamodb:DeleteItem",
                "dynamodb:Query",
            ],
            resources=config_table_resources,
        )
        self._api_fn.lambda_construct.add_to_role_policy(config_policy)
        self._create_worker.add_to_role_policy(config_policy)
        self._delete_worker.add_to_role_policy(config_policy)

        # Metadata only, no item access, and only on the API function — it is the one
        # that serves ``GET /indexes/health``, whose probe uses ``describe_table`` to
        # prove the table exists and the role reaches it without reading a row. Kept
        # out of ``config_policy`` so the two workers, which have no health route, do
        # not inherit a permission they never call. Its absence made the domain report
        # ``error`` on a healthy deployment — found by the post-deploy smoke check.
        self._api_fn.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:DescribeTable"],
                resources=[config_table_arn],
            )
        )

        # S3 Vectors. Both ARN forms are required: bucket-level actions
        # (Create/DeleteIndex) authorize on the bucket, while vector-level
        # actions (Put/Get/Delete/ListVectors) authorize on the *index*
        # sub-resource. With only the bucket ARN a PutVectors call is denied with
        # an AccessDenied that names the bucket, which reads like a bucket-policy
        # problem rather than a missing resource ARN.
        s3v_bucket_arn = self._props.s3_vector_bucket_arn
        s3v_resources = [s3v_bucket_arn, f"{s3v_bucket_arn}/index/*"]

        s3v_lifecycle_policy = iam.PolicyStatement(
            sid="S3VectorsIndexLifecycle",
            actions=[
                "s3vectors:CreateIndex",
                "s3vectors:DeleteIndex",
                "s3vectors:GetIndex",
                "s3vectors:ListIndexes",
            ],
            resources=s3v_resources,
        )
        self._create_worker.add_to_role_policy(s3v_lifecycle_policy)
        self._delete_worker.add_to_role_policy(s3v_lifecycle_policy)

        # Vector-data plane. Granted to the API function, which owns the single
        # ingestion write path AND the query path (see
        # backend/src/indexes/infra/vector_store.py for why pipeline nodes are not
        # granted these directly).
        #
        # `QueryVectors` is the similarity search behind
        # `POST /v1/indexes/vector-routes/{alias}/query`, and it is a DISTINCT action
        # from the get-by-key `GetVectors`. Omitting it made every read of an
        # s3_vector-backed route fail with a 403 that named the action but read like
        # a bucket-policy problem — while writes to the same index succeeded, because
        # `PutVectors` was granted. OpenSearch-backed routes were unaffected, so the
        # gap stayed invisible until the first S3 Vectors route was queried live
        # (`audio-speaker-segment`, by `voice-index-match`). Asserted by a test.
        s3v_data_policy = iam.PolicyStatement(
            sid="S3VectorsDataPlane",
            actions=[
                "s3vectors:PutVectors",
                "s3vectors:GetVectors",
                "s3vectors:ListVectors",
                "s3vectors:QueryVectors",
                "s3vectors:DeleteVectors",
                "s3vectors:GetIndex",
            ],
            resources=s3v_resources,
        )
        self._api_fn.lambda_construct.add_to_role_policy(s3v_data_policy)
        # The delete worker removes an index outright; the create worker never
        # touches vector data.
        self._delete_worker.add_to_role_policy(
            iam.PolicyStatement(
                sid="S3VectorsDeleteVectorsOnIndexTeardown",
                actions=["s3vectors:ListVectors", "s3vectors:DeleteVectors"],
                resources=s3v_resources,
            )
        )

        self._api_fn.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[self._props.event_bus.event_bus_arn],
            )
        )

        # OpenSearch access for the vector-ingestion write path. The API assumes
        # the FGAC-mapped category role rather than adopting it as its execution
        # role, so this grant is `sts:AssumeRole` on exactly that role — not
        # `es:ESHttp*`, which the assumed role already carries via
        # `domain.grant_read_write` in the search platform construct.
        self._props.opensearch_role.grant_assume_role(
            self._api_fn.lambda_construct.function.grant_principal
        )

    # ------------------------------------------------------------------
    # Per-tenant content indexes (design 7.4)
    # ------------------------------------------------------------------

    def _create_content_index_planes(self) -> None:
        """One reconcile plane per family. Assets and entities read Schema's block
        mappings; vectors take no block field, so their plane reads no catalog."""
        props = self._props
        self.content_index_planes: dict[str, ContentIndexReconcile] = {}
        for family in ContentIndexConst.FAMILIES:
            reads_catalog = family in ContentIndexConst.SCHEMA_DERIVED_FAMILIES
            self.content_index_planes[family] = ContentIndexReconcile(
                self,
                f"{family.capitalize()}ContentIndex",
                ContentIndexReconcileProps(
                    family=family,
                    environment=props.environment,
                    resource_prefix=props.resource_prefix,
                    event_bus_name=props.event_bus.event_bus_name,
                    factory=props.factory,
                    domain_layer=props.indexes_domain_layer,
                    opensearch_layer=props.opensearch_layer,
                    opensearch_endpoint=props.opensearch_endpoint,
                    reconcile_role=props.reconcile_role,
                    table_name=props.config_table_name,
                    observability=props.observability,
                    api_gateway_endpoint=props.api_gateway_endpoint if reads_catalog else None,
                    removal_policy=props.removal_policy,
                ),
            )

    # ------------------------------------------------------------------
    # Bootstrap Custom Resource
    # ------------------------------------------------------------------

    def _create_bootstrap_custom_resource(self) -> None:
        """Create CR to seed baseline SEARCH_INDEX records at deploy time."""
        stack = cdk.Stack.of(self)
        props = self._props
        resource_prefix = props.resource_prefix
        log_retention = CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS)

        bootstrap_log_group = logs.LogGroup(
            self,
            "BootstrapIndexesLogGroup",
            log_group_name=(f"/aws/lambda/{resource_prefix}-{props.environment}-bootstrap-indexes"),
            retention=log_retention,
            removal_policy=RemovalPolicy.DESTROY,
        )

        bootstrap_fn = lambda_.Function(
            self,
            "BootstrapIndexesFn",
            function_name=f"{resource_prefix}-{props.environment}-bootstrap-indexes",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler=LambdaConst.DEFAULT_HANDLER,
            code=lambda_.Code.from_asset(
                # Resolve to the repo-root real ``backend`` dir (four parents:
                # constructs/domain/ -> constructs/ -> infra/ -> repo root)
                # rather than the ``infra/backend`` symlink, which CodeBuild
                # breaks under core.symlinks=false.
                str(
                    Path(__file__).parent.parent.parent.parent
                    / "backend"
                    / "src"
                    / "indexes"
                    / "workers"
                    / "bootstrap_indexes"
                )
            ),
            timeout=Duration.minutes(5),
            memory_size=LambdaConst.Memory.API_LIGHT,
            description="Bootstrap CR — upserts baseline SEARCH_INDEX records",
            log_group=bootstrap_log_group,
            environment={
                "POWERTOOLS_SERVICE_NAME": "bootstrap-indexes",
                "POWERTOOLS_LOG_LEVEL": "INFO",
            },
        )

        config_table_arn = (
            f"arn:aws:dynamodb:{stack.region}:{stack.account}:table/{props.config_table_name}"
        )
        bootstrap_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                    "dynamodb:Query",
                ],
                resources=[config_table_arn, f"{config_table_arn}/index/*"],
            )
        )

        provider = CustomResourceProvider(
            self,
            "BootstrapIndexesProvider",
            props=CustomResourceProviderProps(
                handler=bootstrap_fn,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )

        CustomResource(
            self,
            "BootstrapIndexesCR",
            service_token=provider.service_token,
            properties={
                "CONFIG_TABLE_NAME": props.config_table_name,
                # The records themselves, generated from the SAME canonical module
                # the provisioner builds the physical indexes from
                # (`backend/src/indexes/infra/vector_mappings.py`). The seeder is
                # bundled with no layers and cannot import it, so passing the
                # records in is what keeps there from being a second, driftable
                # copy — the previous hand-copied version is where `is_default`
                # came to be hardcoded `True` for every record.
                #
                # This ALSO fixes the deploy hazard `Version` was papering over.
                # CloudFormation re-invokes a custom resource only when a property
                # changes, and `CONFIG_TABLE_NAME` never does, so an edit to the
                # records used to ship the code and never write the rows on any
                # environment that had already run the resource. Now the records
                # are a property, so editing them re-triggers on its own.
                #
                # A single JSON string, not structured properties: CloudFormation
                # coerces every scalar in custom resource properties to a string,
                # which would turn `dimension: 512` into `"512"` and write a string
                # where every numeric comparison and zero-padded sort key expects a
                # number.
                "Declarations": json.dumps(
                    {
                        "indexes": [
                            VectorsConst.index_record(
                                declaration,
                                # Computed, not read from SSM: `vector_bucket_name`
                                # is a pure function of the same two inputs
                                # `S3VectorStore` uses, so deriving it here avoids a
                                # cross-stack dependency on the data plane for a
                                # value that is already determined.
                                bucket_name=ResourceNames.vector_bucket_name(
                                    props.environment, resource_prefix
                                ),
                            )
                            for declaration in VectorsConst.DECLARATIONS
                        ],
                        "routes": list(VectorsConst.ROUTES),
                        # No keyword search-index records: the shared lexical projections
                        # are gone. Each tenant's content-index state is its
                        # CONTENTINDEX# rows, written by the reconciler.
                        "search_indexes": [],
                    },
                    sort_keys=True,
                ),
                # Bump only for a code-only change to the seeder itself; record
                # changes now re-trigger through `Declarations` above.
                # 3: the vector plane replaces the SEARCH_INDEX baselines with
                # VECTOR_INDEX + VECTOR_ROUTE records taken from synth.
                # 4: declarations 5 and 6. Strictly redundant —
                # `Declarations` changed, so CloudFormation re-invokes regardless —
                # and bumped anyway because the plan calls for it at both sites and a
                # reader should not have to reason about which property carries the
                # trigger to know whether a deploy will land.
                # 5: declaration 7, the fused-family index. Same redundancy, same
                # reason.
                # 6: declarations 8 and 9, an audio asset's own two families.
                # 7: the three system SEARCH_INDEX records. Strictly redundant —
                # `Declarations` gained a key, so CloudFormation re-invokes anyway —
                # and bumped for the same reason as 4 and 5: a reader should not have
                # to work out which property carried the trigger.
                "Version": "7",
            },
        )

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def api_fn(self) -> ApiLambdaConstruct:
        """The Index Service API Lambda construct."""
        return self._api_fn
