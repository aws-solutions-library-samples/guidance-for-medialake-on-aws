"""CollectionsServiceStack — owns ``/collections`` plus the async workers.

Fully self-contained: shared resources (VPC, API Gateway + authorizer, the
collections table name/ARN/stream ARN, the OpenSearch endpoint and ``collections``
category role, the event bus) are resolved from SSM rather than cross-stack
references. The table itself and the OpenSearch ``collections`` category live in
``DataPlaneStack``.

Five Lambdas:

* ``collections-api`` — every route (``/collections`` + ``/collection-types``)
  behind the single custom authorizer.
* ``collections-indexer`` — DynamoDB Streams ESM projecting **core rows** into
  ``collections-0001``. Only ``SK=META#CORE`` is filtered in, because sharing
  lives on the core row (the ``shared_with_users`` / ``shared_with_teams`` maps)
  rather than in separate share items.
* ``collections-cleanup`` — removes membership when an asset is **purged**
  (``AssetPermanentlyDeleted`` / connector ``ObjectDeleted``). Trash events are
  deliberately not routed here: trashing is reversible, so membership is kept and
  the read path hides trashed assets.
* ``collections-rule-evaluator`` — scheduled sweep plus the change-driven
  (``AssetMetadataUpdated``) re-evaluation, so a smart collection populates once
  the metadata actually exists instead of on a blind timer.
* ``collections-purge-sweep`` — hard-deletes collections past their 30-day
  recovery window.

Every worker has its own dead-letter queue.
"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as events_targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_ssm as ssm

from constants import CollectionsService, EnvVars, SSMPaths
from constants import OpenSearch as OsConst
from constructs._cdk import Construct
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.compute.api_lambda import ApiLambdaConstruct
from constructs.compute.opensearch_client_layer import OpenSearchClientLayerConstruct
from constructs.compute.python_lambda import PythonLambdaConstruct
from constructs.core import (
    ManagedDeadLetterQueue,
    ManagedDeadLetterQueueProps,
    core_vpc_subnet_attributes,
    import_alarm_topic,
)
from constructs.core.role_import import import_same_account_role
from constructs.data.app_bus import AppBusTarget, app_bus_rule
from constructs.edge.rest_api import BaseApiGateway

# The domain-collections layer ships ``domain/`` + ``infra/``, so they are
# excluded from every function bundle.
_EXCLUDE = ["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"]


@dataclass
class CollectionsServiceStackProps:
    """Properties for CollectionsServiceStack (cross-stack values via SSM)."""

    environment: str
    resource_prefix: str
    event_bus_name: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class CollectionsServiceStack(Stack):
    """Collections Service — API, index projection, cleanup, and rule evaluation."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: CollectionsServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self._props = props
        environment = props.environment
        resource_prefix = props.resource_prefix
        # Every dead-letter queue's depth alarm notifies the platform alarm topic.
        alarm_topic = import_alarm_topic(
            self,
            "PlatformAlarmTopic",
            resource_prefix=resource_prefix,
            environment=environment,
        )

        # ── SSM lookups ──────────────────────────────────────────────
        table_arn = ssm.StringParameter.value_for_string_parameter(
            self, CollectionsService.SSMPaths.table_arn(resource_prefix, environment)
        )
        table_name = ssm.StringParameter.value_for_string_parameter(
            self, CollectionsService.SSMPaths.table_name(resource_prefix, environment)
        )
        stream_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            CollectionsService.SSMPaths.table_stream_arn(resource_prefix, environment),
        )
        authorizer_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.api_gateway_authorizer_id(resource_prefix, environment)
        )
        opensearch_endpoint = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.opensearch_endpoint(resource_prefix, environment)
        )
        # Base URL for the share dialog's directory read. The SSM value includes the
        # ``/v1`` stage, which is exactly what shared_utilities.service_urls expects —
        # it appends a BARE path. Stripping the stage would resolve every internal
        # call to an unmatched route, and API Gateway answers 403 BEFORE the
        # authorizer runs, so the picker would silently come back empty.
        api_gateway_endpoint = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.api_gateway_rest_api_endpoint(resource_prefix, environment)
        )
        # Curated cover art lives in the managed Display bucket (presentation-art).
        display_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.display_bucket_name(resource_prefix, environment)
        )
        vpc_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_vpc_id(resource_prefix, environment)
        )
        lambda_sg_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_lambda_sg_id(resource_prefix, environment)
        )

        # ── Resource reconstruction ──────────────────────────────────
        # One shared helper pairs each private subnet with the AZ it is
        # actually in, and uses all of them -- see constructs/core/vpc_import.py.
        _core_subnets = core_vpc_subnet_attributes(
            self, resource_prefix=resource_prefix, environment=environment
        )
        vpc = ec2.Vpc.from_vpc_attributes(
            self,
            "Vpc",
            vpc_id=vpc_id,
            **_core_subnets,
        )
        lambda_sg = ec2.SecurityGroup.from_security_group_id(self, "LambdaSg", lambda_sg_id)

        # Import by ARN only (CDK forbids both tableArn and tableName); the ARN
        # carries the name for grants. GSI4 is declared so index-scoped grants and
        # the reverse-lookup query are permitted.
        #
        # ``encryption_key`` is not optional here. The table is created in
        # DataPlaneStack with a customer-managed key, and DynamoDB decrypts with
        # the CALLER's credentials — so every grant_read_write_data below must also
        # carry kms:Decrypt / kms:GenerateDataKey. An imported table has no key
        # unless it is passed, so CDK silently issued DynamoDB-only grants and
        # every write failed at runtime with
        # ``KMS key access denied ... not authorized to perform: kms:Decrypt``.
        # Passing the key lets CDK attach the KMS statements itself rather than
        # hand-rolling them per function.
        table_kms_key = kms.Key.from_key_arn(
            self,
            "TableKmsKey",
            ssm.StringParameter.value_for_string_parameter(
                self, SSMPaths.core_kms_key_arn(resource_prefix, environment)
            ),
        )
        collections_table = dynamodb.Table.from_table_attributes(
            self,
            "CollectionsTable",
            table_arn=table_arn,
            table_stream_arn=stream_arn,
            global_indexes=[CollectionsService.GSI_ASSET_COLLECTIONS],
            encryption_key=table_kms_key,
        )

        rest_api = BaseApiGateway.import_rest_api(
            self,
            "SharedApi",
            resource_prefix=resource_prefix,
            environment=environment,
            deploy_time=True,
        )

        domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            domain_name="collections",
            resource_prefix=resource_prefix,
            environment=environment,
        )
        opensearch_layer = OpenSearchClientLayerConstruct.from_ssm_lookup(
            self,
            "OsClientLayer",
            environment=environment,
            resource_prefix=resource_prefix,
        )

        collections_os_role_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.opensearch_category_role_arn(
                resource_prefix, environment, CollectionsService.FGAC_CATEGORY
            ),
        )
        # The shared collections FGAC category role — already mapped to
        # ``collections-*`` in DataPlaneStack — is the execution role for the
        # search-backed Lambdas. Using it (rather than an inline ``es:ESHttp*``
        # on ``*``) keeps OpenSearch access least-privilege and consistent with
        # how the other domains do it.
        collections_os_role = import_same_account_role(
            self, "CollectionsOsRole", collections_os_role_arn
        )

        event_bus = events.EventBus.from_event_bus_name(self, "AppEventBus", props.event_bus_name)

        common_env = {
            CollectionsService.TABLE_ENV_VAR: table_name,
        }
        # Both keys are REQUIRED by the layer's get_client(), which reads them with
        # os.environ[...] and raises KeyError otherwise. OPENSEARCH_REGION was
        # missing, so every search-using collections Lambda failed with
        # ``KeyError: 'OPENSEARCH_REGION'`` on a dev account.
        opensearch_env = {
            "OPENSEARCH_ENDPOINT": opensearch_endpoint,
            "OPENSEARCH_REGION": self.region,
            "OPENSEARCH_COLLECTION_INDEX": OsConst.INDEX_COLLECTIONS,
        }

        factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=environment,
                resource_prefix=resource_prefix,
                event_bus_name=props.event_bus_name,
                vpc=vpc,
                lambda_sg=lambda_sg,
            ),
        )

        # ── collections-api ──────────────────────────────────────────
        # Rule PREVIEW and "Evaluate Now" run the same OpenSearch match the
        # evaluator worker does, so the API needs the search client, the FGAC role
        # and VPC attachment. Without them ``_build_matcher`` returns None and both
        # endpoints answer ``evaluated: False`` forever — the guard that stops a
        # missing backend from deleting membership, but with the feature simply
        # absent. Found on a dev account: preview returned 200 with
        # ``evaluated: False`` on every call.
        self._api = factory.api_function(
            "CollectionsApi",
            entry="backend/src/collections/api",
            handler="handler.handler",
            resource_path="collections",
            rest_api=rest_api,
            authorizer_id=authorizer_id,
            domain_layer=domain_layer,
            description="Collections Service API",
            exclude=_EXCLUDE,
            layers_extra=[opensearch_layer],
            execution_role=collections_os_role,
            vpc=True,
            environment_variables={
                **common_env,
                **opensearch_env,
                EnvVars.PLATFORM_API_BASE_URL: api_gateway_endpoint,
                # Curated cover art (presentation-art). Stored in the managed
                # Display bucket and served at /media/display/*; never registered
                # as an Asset, so it cannot reach asset search or count toward a
                # collection's asset_count.
                "DISPLAY_BUCKET": display_bucket_name,
            },
        )
        collections_table.grant_read_write_data(self._api.function)
        event_bus.grant_put_events_to(self._api.function)

        # PUT/DELETE /collections/{id}/cover-art/{slot}. Tenant confinement is NOT
        # in this policy: one API role serves every tenant, so there is no single
        # prefix to scope to. It comes from the key being derived from the
        # authenticated request context in shared_utilities.display_art. The
        # bucket policy's job is keeping principals with accidental broad
        # PutObject (pipeline roles) out entirely; see DisplayBucket.
        #
        # The tagging actions are load-bearing: replacing a cover TAGS the previous
        # object and the bucket's lifecycle rule reclaims what is tagged. Without
        # them the supersede call fails as a swallowed best-effort write, so covers
        # still change correctly and replaced objects accumulate forever.
        self._api.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="CollectionsWritePresentationArt",
                actions=[
                    "s3:PutObject",
                    "s3:GetObject",
                    "s3:DeleteObject",
                    "s3:PutObjectTagging",
                    "s3:GetObjectTagging",
                    "s3:DeleteObjectTagging",
                ],
                resources=[f"arn:aws:s3:::{display_bucket_name}/tenant/*"],
            )
        )

        # GET /collections/shareable-principals reads the user and team directories
        # over SigV4 so that PICKING a principal needs only the permission to share,
        # not the tenant-wide authority to enumerate users. Scoped to those two exact
        # list routes — read-only, no detail routes, no write methods. The capability
        # ceiling on top of this is the ``collections-service`` entry in
        # ``_seed_service_registry`` (api_stack.py), which grants list capabilities
        # only; this IAM grant is network reachability, that grant is authority, and
        # both are required.
        for route in ("users", "teams"):
            self._api.function.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["execute-api:Invoke"],
                    resources=[
                        f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/v1/{route}"
                    ],
                )
            )

        # ``/collection-types`` is a second top-level resource served by the same
        # Lambda; the factory wires one resource_path, so attach the other here.
        self._attach_collection_types_resource(rest_api, authorizer_id)

        # ── collections-indexer (DynamoDB Streams → OpenSearch) ──────
        indexer_dlq = ManagedDeadLetterQueue(
            self,
            "IndexerDlq",
            props=ManagedDeadLetterQueueProps(
                name="collections-indexer",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="collections",
                alarm_topic=alarm_topic,
            ),
        )
        self._indexer = factory.worker_function(
            "CollectionsIndexerFn",
            function_name="collections-indexer",
            entry="backend/src/collections/workers/index_collections",
            domain_layer=domain_layer,
            layers_extra=[opensearch_layer],
            execution_role=collections_os_role,
            vpc=True,
            environment_variables={**common_env, **opensearch_env},
            description="Collections indexer — DynamoDB Streams to OpenSearch collections-0001",
            exclude=_EXCLUDE,
        )
        self._indexer.function.add_event_source(
            lambda_events.DynamoEventSource(
                collections_table,
                starting_position=lambda_.StartingPosition.TRIM_HORIZON,
                batch_size=25,
                max_batching_window=Duration.seconds(5),
                retry_attempts=3,
                bisect_batch_on_error=True,
                report_batch_item_failures=True,
                on_failure=lambda_events.SqsDlq(indexer_dlq.queue),
                filters=[
                    # Only the collection core row is projected. Sharing changes
                    # are MODIFYs of this same item (the shared_with_* maps live
                    # here), so no separate share-record filter is needed.
                    lambda_.FilterCriteria.filter(
                        {
                            "dynamodb": {
                                "Keys": {
                                    "SK": {
                                        "S": lambda_.FilterRule.is_equal(
                                            CollectionsService.CORE_SORT_KEY
                                        )
                                    }
                                }
                            }
                        }
                    ),
                ],
            )
        )

        # ── collections-cleanup (asset purge → membership removal) ───
        cleanup_dlq = ManagedDeadLetterQueue(
            self,
            "CleanupDlq",
            props=ManagedDeadLetterQueueProps(
                name="collections-cleanup",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="collections",
                alarm_topic=alarm_topic,
            ),
        )
        self._cleanup = factory.worker_function(
            "CollectionsCleanupFn",
            function_name="collections-cleanup",
            entry="backend/src/collections/workers/asset_cleanup",
            domain_layer=domain_layer,
            vpc=True,
            environment_variables=common_env,
            description="Collections cleanup — removes membership when an asset is purged",
            exclude=_EXCLUDE,
        )
        collections_table.grant_read_write_data(self._cleanup.function)
        event_bus.grant_put_events_to(self._cleanup.function)

        # Only PURGE events. AssetSoftDeletedToTrash is intentionally absent:
        # trashing is reversible, so membership survives and the collection
        # contents view filters trashed assets at read time.
        app_bus_rule(
            self,
            "AssetPurgedCleanupRule",
            event_bus=event_bus,
            description="Remove collection membership when an asset is permanently deleted",
            event_pattern=events.EventPattern(
                source=[
                    CollectionsService.ConsumedEvents.ASSET_EVENT_SOURCE,
                    CollectionsService.ConsumedEvents.CONNECTOR_EVENT_SOURCE,
                ],
                detail_type=[
                    CollectionsService.ConsumedEvents.ASSET_PERMANENTLY_DELETED,
                    CollectionsService.ConsumedEvents.OBJECT_DELETED,
                ],
            ),
            targets=[
                AppBusTarget.function(
                    self._cleanup.function,
                    dead_letter_queue=cleanup_dlq.queue,
                    retry_attempts=2,
                )
            ],
        )

        # ── collections-rule-evaluator ───────────────────────────────
        evaluator_dlq = ManagedDeadLetterQueue(
            self,
            "RuleEvaluatorDlq",
            props=ManagedDeadLetterQueueProps(
                name="collections-rules",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="collections",
                alarm_topic=alarm_topic,
            ),
        )
        self._evaluator = factory.worker_function(
            "CollectionsRuleEvaluatorFn",
            function_name="collections-rule-evaluator",
            entry="backend/src/collections/workers/rule_evaluator",
            domain_layer=domain_layer,
            layers_extra=[opensearch_layer],
            execution_role=collections_os_role,
            vpc=True,
            environment_variables={
                **common_env,
                **opensearch_env,
                # Rules are evaluated against the tenant's assets index
                # (`assets_{t}_read`, kind asset), derived per tenant.
            },
            description="Collections rule evaluator — bidirectional dynamic membership",
            exclude=_EXCLUDE,
        )
        collections_table.grant_read_write_data(self._evaluator.function)
        event_bus.grant_put_events_to(self._evaluator.function)

        # Scheduled sweep — the baseline freshness guarantee.
        events.Rule(
            self,
            "RuleEvaluationSchedule",
            description="Periodic dynamic-collection rule evaluation",
            schedule=events.Schedule.rate(
                Duration.minutes(CollectionsService.RULE_EVALUATION_INTERVAL_MINUTES)
            ),
            targets=[
                events_targets.LambdaFunction(
                    self._evaluator.function,
                    dead_letter_queue=evaluator_dlq.queue,
                    retry_attempts=2,
                )
            ],
        )

        # Change-driven re-evaluation — fires once an asset's metadata/embeddings
        # actually land, so smart collections are correct at the right time
        # rather than up to a full sweep interval stale.
        app_bus_rule(
            self,
            "AssetMetadataChangedRule",
            event_bus=event_bus,
            description="Re-evaluate dynamic collections when asset metadata changes",
            event_pattern=events.EventPattern(
                source=[CollectionsService.ConsumedEvents.ASSET_EVENT_SOURCE],
                detail_type=[CollectionsService.ConsumedEvents.ASSET_METADATA_UPDATED],
            ),
            targets=[
                AppBusTarget.function(
                    self._evaluator.function,
                    dead_letter_queue=evaluator_dlq.queue,
                    retry_attempts=2,
                )
            ],
        )

        # ── collections-purge-sweep ──────────────────────────────────
        self._purge = factory.worker_function(
            "CollectionsPurgeSweepFn",
            function_name="collections-purge-sweep",
            entry="backend/src/collections/workers/purge_sweep",
            domain_layer=domain_layer,
            vpc=True,
            # DISPLAY_BUCKET so the sweep can RELEASE a purged collection's cover
            # art. The Display bucket's lifecycle rule reclaims only objects tagged
            # medialake-superseded, so purging the row that referenced an object
            # without tagging it leaves an orphan nothing will ever reclaim.
            environment_variables={**common_env, "DISPLAY_BUCKET": display_bucket_name},
            description="Collections purge sweep — hard-deletes expired soft-deleted collections",
            exclude=_EXCLUDE,
        )
        collections_table.grant_read_write_data(self._purge.function)
        # Tagging only — the sweep never reads, writes or deletes the bytes. The
        # 30-day lifecycle rule performs the actual reclamation, which is what keeps
        # a mistaken purge recoverable for that window.
        self._purge.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="CollectionsReleasePresentationArt",
                actions=["s3:PutObjectTagging", "s3:GetObjectTagging"],
                resources=[f"arn:aws:s3:::{display_bucket_name}/tenant/*"],
            )
        )

        purge_dlq = ManagedDeadLetterQueue(
            self,
            "PurgeSweepDlq",
            props=ManagedDeadLetterQueueProps(
                name="collections-purge",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="collections",
                alarm_topic=alarm_topic,
            ),
        )

        events.Rule(
            self,
            "PurgeSweepSchedule",
            description="Daily purge of collections past their recovery window",
            schedule=events.Schedule.rate(
                Duration.hours(CollectionsService.PURGE_SWEEP_INTERVAL_HOURS)
            ),
            targets=[
                events_targets.LambdaFunction(
                    self._purge.function,
                    dead_letter_queue=purge_dlq.queue,
                    retry_attempts=2,
                )
            ],
        )

        # Grant the indexer + evaluator OpenSearch access via the shared
        # collections FGAC category role mapping.
        self._grant_opensearch_access()

        self._create_api_deployment()
        self._create_outputs()

    # -- helpers -----------------------------------------------------------

    def _attach_collection_types_resource(self, rest_api, authorizer_id: str) -> None:
        """Wire ``/collection-types`` (+ ``/{typeId}``) onto the same Lambda.

        Collection types are a small tenant-config surface served by the same
        Lambda; giving them their own top-level resource keeps the URL honest
        rather than nesting them under a collection id.

        The authorizer is applied by L1 override (``CfnMethod``) — the same
        mechanism ``ApiLambdaConstruct`` uses — because the shared authorizer is
        resolved from SSM as a bare id, and CDK's L2 ``Authorizer`` cannot be
        constructed from one.
        """
        from aws_cdk import aws_apigateway as apigw

        integration = apigw.LambdaIntegration(
            self._api.function, proxy=True, allow_test_invoke=False
        )

        types_resource = rest_api.root.add_resource("collection-types")
        type_id_resource = types_resource.add_resource("{typeId}")

        created: list[apigw.Method] = []
        for resource, methods in (
            (types_resource, ("GET", "POST")),
            (type_id_resource, ("GET", "PUT", "DELETE")),
        ):
            for method in methods:
                created.append(resource.add_method(method, integration))

        for method_construct in created:
            cfn_method = method_construct.node.default_child
            if cfn_method is not None:
                cfn_method.authorization_type = "CUSTOM"  # type: ignore[attr-defined]
                cfn_method.authorizer_id = authorizer_id  # type: ignore[attr-defined]

    def _grant_opensearch_access(self) -> None:
        """No-op: OpenSearch access comes from the FGAC category execution role.

        The indexer and evaluator run **as** the shared ``collections`` category
        role, which DataPlaneStack maps to ``collections-*`` (and which carries
        the read grant the evaluator needs for the asset projection). An inline
        ``es:ESHttp*`` on ``"*"`` would be both redundant and far wider than the
        access those functions actually need.
        """

    def _create_api_deployment(self) -> None:
        """Trigger an API Gateway deployment so the routes go live."""
        from constructs.edge.api_deployment import ApiDeploymentTrigger

        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
            stack_label="CollectionsServiceStack",
            depends_on=[self._api],
        )

    def _create_outputs(self) -> None:
        CfnOutput(
            self,
            "CollectionsApiFunctionName",
            value=self._api.function.function_name,
            description="Collections Service API Lambda function name",
        )
        CfnOutput(
            self,
            "CollectionsIndexerFunctionName",
            value=self._indexer.function.function_name,
            description="Collections indexer Lambda function name",
        )
        CfnOutput(
            self,
            "CollectionsCleanupFunctionName",
            value=self._cleanup.function.function_name,
            description="Collections cleanup Lambda function name",
        )
        CfnOutput(
            self,
            "CollectionsRuleEvaluatorFunctionName",
            value=self._evaluator.function.function_name,
            description="Collections rule evaluator Lambda function name",
        )

    # -- accessors ---------------------------------------------------------

    @property
    def api_function(self) -> ApiLambdaConstruct:
        """The Collections API Lambda construct."""
        return self._api
